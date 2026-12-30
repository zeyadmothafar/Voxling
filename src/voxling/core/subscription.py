"""A Voxling subscription: the plan, how much of this month's allowance is used, and when it resets.

The app side of a subscription that Voxling's service serves. A subscriber buys a
plan through Stripe Checkout and gets a *Voxling key* by email. The backend meters a monthly dollar
allowance per plan and tells the app the share that is used, never dollars.

**Who is a subscriber.** Whoever has a Voxling key saved. The key setup saves it like every other
key, in Windows Credential Manager through ``ctx.secrets``, under ``KEY_NAME`` (the entry
``Voxling:voxling``). No key:
the user brings their own key and sees dollars (``is_subscriber``).

**The status.** ``SubscriptionStatus`` is what the backend answers (``from_json`` reads its reply,
defensively). A ``StatusSource`` fetches it for a key: ``core.service.BackendSource`` in the running app
(``app.py`` sets it), ``NoBackend`` until then (it knows nothing, and makes no network call), and tests use
``FixedSource``. ``Subscription`` keeps the last status for ``MAX_AGE_S`` and fetches on a thread of its own, so a slow
backend never holds up a window. Plan names come from the backend, never from here.

Imports nothing heavy (no Qt, no network).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

from .types import ProviderError

log = logging.getLogger("voxling.subscription")

KEY_NAME = "voxling"  # the SecretStore name of a Voxling key (Credential Manager: "Voxling:voxling")
MAX_AGE_S = 300.0  # a status is fetched again after this long


def _number(value: Any) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) and v > 0 else 0.0


def _is_number(value: Any) -> bool:
    """A real, finite number that is not below zero (never True or False, never text that only looks like one)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


@dataclass(frozen=True)
class FirstDays:
    """The first days of a new plan: only a part of the month can be used until the rest opens."""

    share: float  # 0..1: how much of the month's allowance that part is
    used_share: float  # 0..1: how much of that part is used
    opens_at: datetime  # when the rest opens (UTC)

    @property
    def used_up(self) -> bool:
        return self.used_share >= 1

    @classmethod
    def from_json(cls, data: Any) -> "FirstDays | None":
        """``{"share_percent": 30, "used_percent": 63, "opens_at": "2026-12-29T14:05:00.000Z"}``; None when it can't be read."""
        if not isinstance(data, dict):
            return None
        share, opens_at = min(1.0, _number(data.get("share_percent")) / 100), moment(data.get("opens_at"))
        if not share or opens_at is None:
            return None
        return cls(share=share, used_share=min(1.0, _number(data.get("used_percent")) / 100), opens_at=opens_at)


def moment(value: Any) -> datetime | None:
    """A point in time as the service writes it, in UTC; None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        at = datetime.fromisoformat(value.strip())
        at = at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)
        return at.astimezone(timezone.utc) if 2000 < at.year < 3000 else None  # beyond that Windows has no local time
    except (ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class SubscriptionStatus:
    """Where a subscription stands this month, in shares: what the allowance is in dollars, the app does not know."""

    plan: str  # the plan's name as the backend gives it
    used_share: float  # 0..1 of this month's allowance used (1 once it is all used)
    resets_on: date | None  # the day the allowance starts again
    active: bool = True
    can_manage: bool = False  # there is a subscription to manage (a tester's key has none)
    # Optional, from the backend: the share of the allowance each kind took (kind -> 0..1).
    by_kind: Mapping[str, float] = field(default_factory=dict)
    first_days: FirstDays | None = None  # only in the first days of a new plan
    ends_at: datetime | None = None  # the plan was cancelled: it works until then and does not renew (UTC)
    # False when the backend's reply gave no usable number for what is used (missing, null, text, not finite): the
    # share above is then 0 only for want of one, and nothing may run on it without asking (``core.standing``).
    used_known: bool = True

    @property
    def last_month(self) -> bool:
        """The plan was cancelled and ends before its allowance would start again. (A plan paid by the year may have months left.)"""
        return self.active and self.ends_at is not None and (self.resets_on is None or self.ends_at.date() <= self.resets_on)

    def held_back(self, now: datetime | None = None) -> FirstDays | None:
        """The first days while they last: a status that is held may be older than the moment the rest opened."""
        first = self.first_days
        return first if first is not None and (now or datetime.now(timezone.utc)) < first.opens_at else None

    @property
    def used_percent(self) -> int:
        """Whole percent; 1% for any use below a percent, 99% until the last cent is used."""
        share = self.used_share
        if share <= 0:
            return 0
        if share >= 1.0:
            return 100
        return max(1, min(99, int(round(share * 100))))

    @classmethod
    def from_json(cls, data: Any) -> "SubscriptionStatus | None":
        """The backend's reply (a dict) as a status; None when it is not one.

        ``{"plan": "...", "used_percent": 21, "resets_on": "2027-01-01", "active": true, "can_manage": true,
        "by_kind": {"conversation": 0.4}}``, and in the first days of a new plan ``first_days`` (``FirstDays.from_json``).
        Once the plan was cancelled for later: ``"ends_at": "2027-01-01T09:30:00.000Z"``."""
        if not isinstance(data, dict):
            return None
        plan = data.get("plan")
        if not isinstance(plan, str) or not plan.strip():
            return None
        resets: date | None = None
        raw = data.get("resets_on")
        if isinstance(raw, str):
            try:
                resets = date.fromisoformat(raw[:10])
            except ValueError:
                resets = None
        by_kind = data.get("by_kind") if isinstance(data.get("by_kind"), dict) else {}
        shares = {str(k)[:40]: min(1.0, _number(v)) for k, v in by_kind.items() if _number(v) > 0}
        return cls(plan=plan.strip()[:60], used_share=min(1.0, _number(data.get("used_percent")) / 100), resets_on=resets,
                   active=data.get("active", True) is not False, can_manage=data.get("can_manage") is True, by_kind=shares,
                   first_days=FirstDays.from_json(data.get("first_days")), ends_at=moment(data.get("ends_at")),
                   used_known=_is_number(data.get("used_percent")))


def hours_left(status: SubscriptionStatus, share_per_hour: float | None) -> float | None:
    """Hours of conversation the rest of the allowance lasts, when an hour takes ``share_per_hour`` of it (the user's own
    pace); None without a pace."""
    if share_per_hour is None or not math.isfinite(share_per_hour) or share_per_hour <= 0:
        return None
    return max(0.0, 1.0 - status.used_share) / share_per_hour


# --------------------------------------------------------------------------- who is a subscriber


def voxling_key(secrets: Any) -> str:
    """The saved Voxling key, or "" (none saved, or the store could not be read)."""
    if secrets is None:
        return ""
    try:
        value = secrets.get(KEY_NAME)
    except Exception:
        log.warning("the key store could not be read")
        return ""
    return value.strip() if isinstance(value, str) else ""


def is_subscriber(secrets: Any) -> bool:
    """A Voxling key is saved: the user subscribes and sees their allowance, not dollars."""
    return bool(voxling_key(secrets))


# --------------------------------------------------------------------------- where the status comes from


@runtime_checkable
class StatusSource(Protocol):
    def fetch(self, key: str) -> SubscriptionStatus | None:
        """The status for this key, or None when it cannot be known now. May block; may raise."""
        ...


class NoBackend:
    """No service is set: nothing is known, and nothing goes over the network."""

    def fetch(self, key: str) -> SubscriptionStatus | None:
        return None


class FixedSource:
    """A source that answers the same status every time (tests and the demo)."""

    def __init__(self, status: SubscriptionStatus | None) -> None:
        self.status = status
        self.calls = 0

    def fetch(self, key: str) -> SubscriptionStatus | None:
        self.calls += 1
        return self.status


class Subscription:
    """The subscriber's last known status, fetched from ``source`` at most every ``MAX_AGE_S``."""

    def __init__(self, source: StatusSource | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.source: StatusSource = source or NoBackend()
        self.clock = clock
        self._lock = threading.Lock()
        self._status: SubscriptionStatus | None = None
        self._key = ""
        self._at = -math.inf
        self._status_at = -math.inf  # when the held status itself was read (a fetch that failed keeps the old one)
        self._busy = False
        self._problem: ProviderError | None = None

    def outdated(self) -> None:
        """The service said something that the held status does not say: the next ``refresh`` asks again."""
        with self._lock:
            self._at = -math.inf

    def problem(self, secrets: Any) -> ProviderError | None:
        """Why the last fetch for the key saved now failed, for the user (None when it did not)."""
        key = voxling_key(secrets)
        with self._lock:
            return self._problem if key and key == self._key else None

    def remember(self, key: str, status: SubscriptionStatus) -> None:
        """A status just fetched for ``key`` (the check of a key being saved)."""
        with self._lock:
            self._status, self._key, self._at, self._problem = status, key.strip(), self.clock(), None
            self._status_at = self._at

    def known(self, secrets: Any = None) -> tuple[SubscriptionStatus | None, float]:
        """(the last status for the key saved now, how many seconds ago the service gave it). ``(None, inf)`` when
        none is held. A fetch that failed leaves the older status standing, and its age keeps growing."""
        key = voxling_key(secrets) if secrets is not None else self._key
        with self._lock:
            if not key or key != self._key or self._status is None:
                return None, math.inf
            return self._status, max(0.0, self.clock() - self._status_at)

    def cached(self, secrets: Any = None) -> SubscriptionStatus | None:
        """The last status, for the key saved now (None after the key changed or went)."""
        key = voxling_key(secrets) if secrets is not None else self._key
        with self._lock:
            return self._status if key and key == self._key else None

    def refresh(self, secrets: Any, done: Callable[[SubscriptionStatus | None], None] | None = None, *,
                wait: bool = False, force: bool = False) -> None:
        """Fetch the status unless a fresh one is held; ``done(status)`` follows, on the fetching thread
        (``wait`` True: on this one, before returning)."""
        key = voxling_key(secrets)
        if not key:
            with self._lock:
                self._status, self._key, self._at, self._problem = None, "", -math.inf, None
                self._status_at = -math.inf
            if done is not None:
                done(None)
            return
        with self._lock:
            same = key == self._key
            held = self._status if same else None
            fresh = same and not force and self.clock() - self._at < MAX_AGE_S
            start = not fresh and not self._busy
            if start:
                self._busy = True
        if not start:  # fresh, or a fetch is under way: what is held answers now
            if done is not None:
                done(held)
            return

        def run() -> None:
            status: SubscriptionStatus | None = None
            problem: ProviderError | None = None
            try:
                status = self.source.fetch(key)
            except ProviderError as exc:
                problem = exc
            except Exception:
                log.warning("the subscription status could not be fetched", exc_info=True)
                status = None
            with self._lock:
                self._busy = False
                if status is not None or key != self._key or getattr(problem, "code", "") == "voxling_key_unknown":
                    self._status = status  # otherwise the last one stands: the service could not be asked
                    self._status_at = self.clock() if status is not None else -math.inf
                self._problem = problem
                self._key, self._at = key, self.clock()
                status = self._status
            if done is not None:
                try:
                    done(status)
                except Exception:
                    log.warning("a subscription listener failed", exc_info=True)

        if wait:
            run()
        else:
            threading.Thread(target=run, name="voxling-subscription", daemon=True).start()


_shared: Subscription | None = None
_shared_lock = threading.Lock()


def subscription() -> Subscription:
    """The one subscription every window reads."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = Subscription()
        return _shared


def use_source(source: StatusSource | None) -> Subscription:
    """A fresh shared subscription on ``source`` (the running app: the backend's client; tests)."""
    global _shared
    with _shared_lock:
        _shared = Subscription(source)
        return _shared
