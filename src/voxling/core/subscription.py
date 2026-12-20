"""A Voxling subscription: the plan, how much of this month's allowance is used, and when it resets.

The app side of a subscription that the backend will serve (it is not built yet). A subscriber buys a
plan through Stripe Checkout and gets a *Voxling key* by email. The backend meters a monthly dollar
allowance per plan; the app never shows those dollars as a bill, only the share used and what is left.

**Who is a subscriber.** Whoever has a Voxling key saved. The key setup will save it like every other
key, in Windows Credential Manager through ``ctx.secrets``, under ``KEY_NAME`` (the entry
``Voxling:voxling``), the ``key_name`` of a future ``voxling`` row in the provider catalogue. No key:
the user brings their own key and sees dollars (``is_subscriber``).

**The status.** ``SubscriptionStatus`` is what the backend will answer (``from_json`` reads its reply,
defensively). A ``StatusSource`` fetches it for a key; until the backend exists the only source in the
app is ``NoBackend`` (it knows nothing, and makes no network call), and tests use ``FixedSource``.
``Subscription`` keeps the last status for ``MAX_AGE_S`` and fetches on a thread of its own, so a slow
backend never holds up a window. Plan names come from the backend, never from here.

Imports nothing heavy (no Qt, no network).
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Mapping, Protocol, runtime_checkable
from urllib.parse import urlsplit

log = logging.getLogger("voxling.subscription")

KEY_NAME = "voxling"  # the SecretStore name of a Voxling key (Credential Manager: "Voxling:voxling")
MAX_AGE_S = 300.0  # a status is fetched again after this long
ALLOWED_PORTAL_HOSTS: tuple[str, ...] = ()  # empty: any https address the backend gives (Stripe's portal, ours)


def _number(value: Any) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) and v > 0 else 0.0


def safe_url(url: Any) -> str:
    """The billing portal's address if it is a plain https link, else ""."""
    if not isinstance(url, str) or len(url) > 2000 or any(ord(ch) < 33 for ch in url):
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return ""
    if ALLOWED_PORTAL_HOSTS and parts.hostname.lower() not in ALLOWED_PORTAL_HOSTS:
        return ""
    return url


@dataclass(frozen=True)
class SubscriptionStatus:
    """Where a subscription stands this month. Dollars are the backend's metering, never shown as a bill."""

    plan: str  # the plan's name as the backend gives it
    used_usd: float
    allowance_usd: float
    resets_on: date | None  # the day the allowance starts again
    active: bool = True
    manage_url: str = ""  # the billing portal (https only)
    # Optional, from the backend: the share of the allowance each kind took (kind -> 0..1).
    by_kind: Mapping[str, float] = field(default_factory=dict)

    @property
    def used_share(self) -> float:
        """0..1 of this month's allowance used (1 once it is all used)."""
        if self.allowance_usd <= 0:
            return 1.0 if self.used_usd > 0 else 0.0
        return max(0.0, min(1.0, self.used_usd / self.allowance_usd))

    @property
    def used_percent(self) -> int:
        """Whole percent; 1% for any use below a percent, 99% until the last cent is used."""
        share = self.used_share
        if share <= 0:
            return 0
        if share >= 1.0:
            return 100
        return max(1, min(99, int(round(share * 100))))

    @property
    def left_usd(self) -> float:
        return max(0.0, self.allowance_usd - self.used_usd)

    @property
    def portal(self) -> str:
        return safe_url(self.manage_url)

    @classmethod
    def from_json(cls, data: Any) -> "SubscriptionStatus | None":
        """The backend's reply (a dict) as a status; None when it is not one.

        ``{"plan": "...", "used_usd": 12.3, "allowance_usd": 59, "resets_on": "2027-01-01",
        "active": true, "manage_url": "https://...", "by_kind": {"conversation": 0.4}}``"""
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
        return cls(plan=plan.strip()[:60], used_usd=_number(data.get("used_usd")),
                   allowance_usd=_number(data.get("allowance_usd")), resets_on=resets,
                   active=data.get("active", True) is not False, manage_url=safe_url(data.get("manage_url")),
                   by_kind=shares)


def hours_left(status: SubscriptionStatus, per_hour_usd: float | None) -> float | None:
    """Hours of conversation the rest of the allowance buys at the user's own pace; None without a pace."""
    if per_hour_usd is None or not math.isfinite(per_hour_usd) or per_hour_usd <= 0:
        return None
    return status.left_usd / per_hour_usd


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
    """The backend is not built yet: nothing is known, and nothing goes over the network."""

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
        self._busy = False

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
                self._status, self._key, self._at = None, "", -math.inf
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
            try:
                status = self.source.fetch(key)
            except Exception:
                log.warning("the subscription status could not be fetched", exc_info=True)
                status = None
            with self._lock:
                self._busy = False
                if status is not None or key != self._key:
                    self._status = status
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
    """A fresh shared subscription on ``source`` (tests; and, later, the backend's client)."""
    global _shared
    with _shared_lock:
        _shared = Subscription(source)
        return _shared
