"""Voxling's own service: what a saved Voxling key changes in the app.

A subscriber pastes one key, the Voxling key from their email, and everything works with it: conversations,
jobs, reading aloud, pictures. The app then asks Voxling's own service for everything it
would otherwise ask an AI service with the person's own key. The service checks the key and counts the use
against the plan. Without a Voxling key nothing in this module changes anything.

**The key decides the address.** Every place that calls an AI service takes its address from ``base(key, own)``:
a Voxling key gives the service's address, whatever the settings say, and any other key gives ``own``. So a
Voxling key never goes to another service or a custom server, and a person's own key never goes to Voxling.

**The engine sees views.** ``engine_settings`` and ``engine_secrets`` wrap the user's settings and key store
for everything that talks, plans and speaks (``controller``). While a Voxling key is saved, the
app's default service answers with it, the keys of other AI services are not there (Voxling never falls back to
one of them on its own), and the choices that name a model or a service have the app's own defaults. The user's own choices stay
untouched underneath, for the day the Voxling key is removed.

**The address** is ``DEFAULT_URL``. ``base_urls["voxling"]`` in settings.json may name another one, but only a part of
voxling.app over https, or this PC (tests): any program can write that file, and the key is worth money. Any other
address is not used, and Settings > Your key says so (``address_ignored``).

Imports nothing heavy (no Qt; the network only inside ``BackendSource.fetch``).
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
import time
from datetime import datetime
from typing import Any, Iterator, Mapping
from urllib.parse import urlsplit

from . import subscription
from .date_words import moment_words
from .subscription import KEY_NAME, SubscriptionStatus, voxling_key
from .text import N_, fmt, join
from .types import ProviderError

log = logging.getLogger("voxling.service")

DEFAULT_URL = "https://api.voxling.app"
SITE_URL = "https://voxling.app"  # where a plan is bought
LABEL = "Voxling"
KEY_SHAPE = re.compile(r"vox_[0-9A-Za-z]{40}")
STATUS_TIMEOUT_S = 12.0

# The keys of AI services in the key store: the default one answers with the Voxling key, the rest as not saved.
_AI_KEYS = frozenset({"gemini", "openai", "anthropic", "openrouter", "groq", "cloudflare", "openai-compatible"})

_address = ""  # base_urls["voxling"] of the settings in use ("" = DEFAULT_URL)


# --------------------------------------------------------------------------- the key and the address


def is_voxling_key(key: Any) -> bool:
    """It is meant as a Voxling key (a cut-off one too, so that it never travels to another service)."""
    return isinstance(key, str) and key.strip().startswith("vox_")


def looks_whole(key: str) -> bool:
    return bool(KEY_SHAPE.fullmatch((key or "").strip()))


def configure(settings: Any) -> None:
    """Take the service's address from the settings in use (at start, and after every save)."""
    global _address
    _address = str((getattr(settings, "base_urls", None) or {}).get(KEY_NAME, "") or "").strip()


def _ours(url: str) -> bool:
    """A key may go there: voxling.app and its parts over https, or this PC."""
    from ..brain.providers.base import is_loopback

    try:
        parts = urlsplit(url)
        host, _port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        return False
    if parts.username or parts.password or parts.query or parts.fragment or "\\" in url:
        return False
    if parts.scheme in ("http", "https") and is_loopback(host):
        return True
    return parts.scheme == "https" and (host == "voxling.app" or host.endswith(".voxling.app"))


def address() -> str:
    """The service's address. One in the settings that is not Voxling's own is not used."""
    if not _address:
        return DEFAULT_URL
    if _ours(_address):
        return _address.rstrip("/")
    log.warning("the address for Voxling's service in the settings is not Voxling's own; using %s", DEFAULT_URL)
    return DEFAULT_URL


def address_ignored() -> bool:
    """The settings name another address for the service, and it is not used."""
    return bool(_address) and not _ours(_address)


def base(key: str, own: str = "", version: str = "v1beta") -> str:
    """The base address for a call with ``key``: the service's for a Voxling key, else ``own`` as it is."""
    return f"{address()}/{version}" if is_voxling_key(key) else own


# --------------------------------------------------------------------------- what the engine sees


def _planned(settings: Any) -> dict[str, Any]:
    """The settings that a plan decides: the app's own defaults for everything that names a model or a service."""
    from .config import Settings

    fresh = {name: getattr(Settings, name) for name in (
        "provider", "fast_provider", "decider", "decider_model", "live_engine", "live_model", "live_hear", "live_speak",
        "job_model")}
    stt = str(getattr(settings, "stt", "") or "")
    tts = str(getattr(settings, "tts", "") or "")
    return {
        **fresh,
        "base_urls": {k: v for k, v in (getattr(settings, "base_urls", None) or {}).items() if k == KEY_NAME},
        "stt": stt if stt.split(":", 1)[0] in ("local", "off") else Settings.stt,
        "tts": tts if tts in ("windows", "off") or tts.startswith("gemini:") else Settings.tts,
        # Dollar limits are for people who pay a service themselves; a plan has its monthly allowance.
        "spend_limit_conversation": 0.0, "spend_limit_day": 0.0, "spend_limit_month": 0.0,
    }


_PLANNED = frozenset({"provider", "fast_provider", "decider", "decider_model", "live_engine", "live_model", "live_hear",
                      "live_speak", "job_model", "base_urls", "stt", "tts", "spend_limit_conversation",
                      "spend_limit_day", "spend_limit_month"})


class _EngineSettings:
    """The user's settings, with the plan's values in the places of ``_PLANNED`` while a Voxling key is saved.
    Setting a value sets the user's own."""

    __slots__ = ("own_settings", "_store")

    def __init__(self, settings: Any, secrets: Any) -> None:
        object.__setattr__(self, "own_settings", settings)
        object.__setattr__(self, "_store", secrets)

    def __getattr__(self, name: str) -> Any:
        if name in _PLANNED and voxling_key(self._store):
            return _planned(self.own_settings)[name]
        return getattr(self.own_settings, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self.own_settings, name, value)

    def vendor(self) -> str:
        return self.provider.split(":", 1)[0]

    def model(self) -> str:
        return self.provider.split(":", 1)[1] if ":" in self.provider else ""


class _EngineSecrets:
    """The key store as the engine sees it. Saving and removing go to the user's store."""

    def __init__(self, secrets: Any) -> None:
        self.own_secrets = secrets

    def get(self, name: str) -> str | None:
        if name in _AI_KEYS:
            key = voxling_key(self.own_secrets)
            if key:
                return key if name == "gemini" else None
        value = self.own_secrets.get(name)
        # A Voxling key saved in another service's place would travel to that service.
        return None if name in _AI_KEYS and is_voxling_key(value) else value

    def __getattr__(self, name: str) -> Any:
        if name == "own_secrets":  # not set yet (copying, unpickling)
            raise AttributeError(name)
        return getattr(self.own_secrets, name)

    def __repr__(self) -> str:  # never show what is stored
        return "<EngineSecrets>"


def engine_secrets(secrets: Any) -> Any:
    return secrets if secrets is None or isinstance(secrets, _EngineSecrets) else _EngineSecrets(secrets)


def engine_settings(settings: Any, secrets: Any) -> Any:
    if settings is None or isinstance(settings, _EngineSettings):
        return settings
    return _EngineSettings(settings, own_secrets(secrets))


def own_settings(settings: Any) -> Any:
    """The user's settings behind a view (or the settings themselves)."""
    return settings.own_settings if isinstance(settings, _EngineSettings) else settings


def own_secrets(secrets: Any) -> Any:
    return secrets.own_secrets if isinstance(secrets, _EngineSecrets) else secrets


# --------------------------------------------------------------------------- what can go wrong

_NEW_COPY = N_("Copy the whole key from your Voxling email and paste it in Settings > Your key.")  # tr: a hint for a subscriber; keep "Settings > Your key" as the page is named
_LATER = N_("Try again in a moment.")
# code -> (what happened, what to do, kind, worth another try). The kinds are those of a live conversation:
# only "server" is tried again by itself.
PROBLEMS: dict[str, tuple[str, str, str, bool]] = {
    "voxling_key_unknown": (
        N_("Voxling does not know this key."),  # tr: a subscriber's Voxling key is wrong
        _NEW_COPY, "auth", False),
    "voxling_key_inactive": (
        N_("Your Voxling plan is not active."),  # tr: the subscription ended or a payment failed
        N_("Open Settings > Your key and press Manage subscription to see why."), "auth", False),  # tr: "Manage subscription" is a button; use its translation
    "voxling_allowance_used": (
        N_("You have used all of this month's Voxling allowance."),  # tr: the plan's monthly allowance is used up
        N_("Settings > Your key shows the day it starts again. Manage subscription there has bigger plans."), "quota", False),  # tr: "Manage subscription" is a button; use its translation
    "voxling_first_days": (
        N_("You have used as much of your Voxling plan as you can in its first days."),  # tr: in the first days of a new subscription only a part of the month can be used
        N_("Settings > Your key shows when the rest opens."), "quota", False),  # tr: the rest of the month's allowance, which can be used after the first days
    "voxling_too_fast": (
        N_("Voxling got too many requests at once."), _LATER, "server", True),  # tr: an error for a subscriber
    "voxling_too_many_live": (
        N_("Too many conversations are open with your Voxling key."),  # tr: an error for a subscriber: the same key is in use on several computers
        N_("End one on another computer, or wait a minute."), "limit", False),
    "voxling_too_large": (
        N_("That was too much to send to Voxling at once."),  # tr: an error for a subscriber
        N_("Try it in smaller parts."), "invalid", False),
    "voxling_not_offered": (
        N_("Voxling's service cannot do this yet."),  # tr: an error for a subscriber
        N_("Install the newest version of Voxling, then try again."), "invalid", False),
    "voxling_not_found": (
        N_("Voxling's service cannot do this yet."),
        N_("Install the newest version of Voxling, then try again."), "invalid", False),
    "voxling_video": (
        N_("Voxling could not watch this video."),  # tr: an error for a subscriber
        N_("It may be private, unlisted, age-restricted or live."), "invalid", False),  # tr: a video that could not be summarized
    "voxling_video_long": (
        N_("This video is too long to summarize."), "", "invalid", False),  # tr: an error for a subscriber
    "voxling_busy": (
        N_("Voxling's service is busy right now."), _LATER, "server", True),  # tr: an error for a subscriber
}
# Why a conversation that was going on was closed (the closing's reason).
PROBLEMS_LIVE: dict[str, tuple[str, str, str, bool]] = {
    "voxling_session_open": (
        N_("Voxling still holds the last connection."), _LATER, "busy", True),  # tr: a conversation could not go on after the connection dropped
    "voxling_session_gone": (
        N_("Voxling could not continue the conversation."), N_("Start the conversation again."), "expired", False),  # tr: an error in a conversation
    "voxling_idle": (
        N_("The conversation was closed because nothing was said for two minutes."), N_("Start the conversation again."), "idle", True),  # tr: an error in a conversation
    "voxling_ended": (
        N_("The conversation ended unexpectedly."), N_("Start the conversation again."), "policy", False),  # tr: an error in a conversation
}
# ``voxling_too_fast`` with the reason "room": not too many requests, but other work with the key has to finish first.
BUSY_KEY = N_("Voxling is still busy with your other requests.")  # tr: an error for a subscriber: other work with their key is going on
MISPLACED = N_("This is a Voxling key. Choose \"Voxling key\" under Service, then paste it there.")  # tr: a Voxling key was pasted where another service's key goes; use the translations of "Voxling key" and "Service"
UNREACHABLE = (N_("Voxling could not reach its service."),  # tr: an error for a subscriber: no connection
               N_("Check your internet connection and try again."))
CLOSE_CODES = {4400: "voxling_not_offered", 4402: "voxling_allowance_used", 4403: "voxling_key_inactive", 4405: "voxling_first_days"}
# After one of these the plan's state is not what the app last read.
_PLAN_CHANGED = frozenset({"voxling_key_unknown", "voxling_key_inactive", "voxling_allowance_used", "voxling_first_days"})


def _refusal(body: Any) -> Mapping[str, Any]:
    """What the service says in the body of an answer that is its own refusal (empty when it is not)."""
    if isinstance(body, (bytes, bytearray)):
        body = bytes(body[:4000]).decode("utf-8", "replace")
    if isinstance(body, str):
        if "voxling_" not in body:
            return {}
        try:
            body = json.loads(body)
        except ValueError:
            return {}
    error = body.get("error") if isinstance(body, Mapping) else None
    return error if isinstance(error, Mapping) and str(error.get("code") or "") in PROBLEMS else {}


def code_in(body: Any) -> str:
    """The service's code in an answer's body ("" when the answer is not the service's own)."""
    return str(_refusal(body).get("code") or "")


def rest_opens(opens_at: datetime) -> str:
    """When all of the month can be used, on this PC's clock."""
    return fmt("The rest opens on {when}.", when=moment_words(opens_at))  # tr: the rest of the month's allowance, after the first days of a new plan; {when} is such as "29 December 2026 at 15:05"


def plan_ends(ends_at: datetime) -> str:
    """When a cancelled plan is over, on this PC's clock (never later than it is)."""
    return fmt("Your plan ends on {when} and won't renew.", when=moment_words(ends_at.replace(second=0, microsecond=0)))  # tr: the user cancelled their subscription; {when} is such as "29 December 2026 at 15:05"


def error(code: str, *, status: int | None = None, opens_at: datetime | None = None, reason: str = "") -> ProviderError:
    """The plain sentence for one of the service's codes. ``opens_at``: when the rest of the month opens, if the service
    said it with ``voxling_first_days``; else it is taken from the plan's state the app holds. ``reason``: "room" with
    ``voxling_too_fast`` (``BUSY_KEY``)."""
    message, hint, kind, again = PROBLEMS.get(code) or PROBLEMS_LIVE[code]
    if code == "voxling_too_fast" and reason == "room":
        message = BUSY_KEY
    if code == "voxling_first_days":
        held = subscription.subscription().cached()
        first = held.held_back() if held is not None else None
        opens_at = opens_at or (first.opens_at if first is not None else None)
        hint = rest_opens(opens_at) if opens_at is not None else hint
    if code == "voxling_allowance_used":
        held = subscription.subscription().cached()
        if held is not None and held.last_month:  # there is no day on which it starts again
            hint = join(plan_ends(held.ends_at), N_("To keep it, open Settings > Your key and press Manage subscription."))  # tr: "it" is the user's plan, which they cancelled; "Manage subscription" is a button; use its translation
    if code in _PLAN_CHANGED:
        subscription.subscription().outdated()
    err = ProviderError(message, retryable=again, status=status, hint=hint)
    err.kind, err.code, err.detail = kind, code, ""  # type: ignore[attr-defined]  # as providers.base.make_error
    err.retry_after = None  # type: ignore[attr-defined]
    return err


def problem(body: Any, status: int | None = None) -> ProviderError | None:
    """The error in an answer of the service; None when the answer is not the service's own refusal."""
    said = _refusal(body)
    if not said:
        return None
    err = error(str(said["code"]), status=status, opens_at=subscription.moment(said.get("opens_at")),
                reason=str(said.get("reason") or ""))
    if str(said["code"]) in _PLAN_CHANGED:
        note_stop(str(err), err.hint or "")
    return err


# The last time the plan itself refused a request: when, what happened, and what to do about it.
_stop: tuple[float, str, str] | None = None


def note_stop(message: str, hint: str = "") -> None:
    """The plan refused a request (``problem`` notes it). What asked may know better words for it, and says them here."""
    global _stop
    _stop = (time.perf_counter(), message, hint)  # (time.monotonic takes steps of 16 ms here: longer than a short step)


def plan_stop(since: float) -> tuple[str, str] | None:
    """(what happened, what to do) when the plan refused a request at or after ``since`` (``time.perf_counter``).

    Work in the background is made of many requests, and what asks one of them often only sees that no answer came: a
    summary that was not written, a check nobody answered. Whoever tells the user how it ended asks here for the reason."""
    return _stop[1:] if _stop is not None and _stop[0] >= since else None


def may_send_again(key: Any, err: BaseException | None = None, code: str = "") -> bool:
    """After this went wrong, may the same request go out once more? With a key of one's own: yes. With a Voxling key only when
    it surely counted nothing: it never left this PC, or it was turned away for coming too fast. After anything else it may
    have counted in the person's month already, and would count again."""
    return not is_voxling_key(key) or getattr(err, "kind", "") == "connect" or (code or getattr(err, "code", "")) == "voxling_too_fast"


def closed(code: int | None, reason: str = "") -> ProviderError | None:
    """Why the service closed a conversation; None when it was not the service that did."""
    name = CLOSE_CODES.get(code or 0) or (reason.strip() if reason.strip() in PROBLEMS or reason.strip() in PROBLEMS_LIVE else "")
    return error(name) if name else None


def plain(key: Any, err: BaseException) -> BaseException:
    """``err`` without the name of the AI service behind Voxling, when it came from a call with a Voxling key. What it is
    (its type, kind and code, and whether another try helps) stays."""
    from . import branding

    if is_voxling_key(key) and err.args and isinstance(err.args[0], str):
        hint = str(getattr(err, "hint", "") or "")
        message, new_hint = branding.neutral_notice(err.args[0], hint)
        if (message, new_hint) != (err.args[0], hint):
            err.args = (message, *err.args[1:])
            if hasattr(err, "hint"):
                err.hint = new_hint  # type: ignore[attr-defined]
            if hasattr(err, "detail"):
                err.detail = ""  # type: ignore[attr-defined]
    return err


@contextlib.contextmanager
def own_words(key: Any) -> Iterator[None]:
    """Around a call with ``key``: whatever goes wrong inside is told in Voxling's own words (``plain``)."""
    try:
        yield
    except Exception as exc:
        plain(key, exc)
        raise


def sentence(err: ProviderError) -> str:
    """What happened and what to do, as one text (each part is translated on its own)."""
    return join(str(err), getattr(err, "hint", "") or "")


# --------------------------------------------------------------------------- the plan


class BackendSource:
    """Asks the service how the plan stands (``GET /v1/status``). Raises ``ProviderError``: an unknown key and a
    service that cannot be reached are different things to tell a person."""

    def fetch(self, key: str) -> SubscriptionStatus | None:
        import httpx

        from ..brain.providers.base import USER_AGENT, make_error, remember_secret
        from .private import httpx_guard_sync

        remember_secret(key)
        url = f"{address()}/v1/status"
        try:
            with httpx.Client(timeout=STATUS_TIMEOUT_S, event_hooks={"request": [httpx_guard_sync]}) as client:
                r = client.get(url, headers={"x-goog-api-key": key, "user-agent": USER_AGENT})
        except httpx.HTTPError as exc:
            log.info("the service did not answer (%s)", type(exc).__name__)
            raise make_error(UNREACHABLE[0], hint=UNREACHABLE[1], kind="network", retryable=True) from None
        found = problem(r.content, r.status_code)
        if found is not None:
            raise found
        status = None
        if r.status_code == 200:
            try:
                status = SubscriptionStatus.from_json(r.json())
            except ValueError:
                pass
        if status is None:
            log.info("the service's answer about the plan could not be read (HTTP %s)", r.status_code)
            raise error("voxling_busy", status=r.status_code)
        return status


def email_manage_link(key: str) -> str:
    """Have the service email the links to the customer's own page, and return the sentence to show. Raises
    ``ProviderError`` (with a sentence too). Blocks. The app never gets the links: the page shows invoices and can cancel
    the plan, and whoever has the key could open it. An email reaches only the person who pays."""
    import httpx

    from ..brain.providers.base import USER_AGENT, make_error
    from .private import httpx_guard_sync

    try:
        with httpx.Client(timeout=STATUS_TIMEOUT_S, event_hooks={"request": [httpx_guard_sync]}) as client:
            r = client.post(f"{address()}/v1/manage", headers={"x-goog-api-key": key.strip(), "user-agent": USER_AGENT})
    except httpx.HTTPError as exc:
        log.info("the service did not answer (%s)", type(exc).__name__)
        raise make_error(UNREACHABLE[0], hint=UNREACHABLE[1], kind="network", retryable=True) from None
    if r.status_code != 200:
        raise problem(r.content, r.status_code) or error("voxling_busy", status=r.status_code)
    return MANAGE_SENT


MANAGE_SENT = N_("We sent a link to the email address you subscribed with. It works for one hour.")  # tr: after pressing "Manage subscription"


def check_key(key: str) -> str:
    """Check a key just pasted, or the saved one, and return the sentence to show. Raises ``ProviderError`` (with a
    sentence too) for a key that is wrong or could not be checked. Blocks."""
    key = (key or "").strip()
    if not looks_whole(key):
        raise error("voxling_key_unknown")
    status = BackendSource().fetch(key)
    assert status is not None
    subscription.subscription().remember(key, status)
    if not status.active:
        return N_("The key is right, but your Voxling plan is not active. Manage subscription shows why.")  # tr: "Manage subscription" is a button; use its translation
    return fmt("It works. Your plan is {plan}.", plan=status.plan)  # tr: the result of checking a Voxling key; {plan} is a plan's name, such as Plus
