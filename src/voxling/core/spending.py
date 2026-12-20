"""What Voxling spends at the AI services for the user, and the limits the user sets on it.

Every paid call (a conversation's turn, a typed task's model call, a screen-worker step, a check,
a generated picture) is written to one local ledger in the data folder, one line per call::

    %LOCALAPPDATA%\\Voxling\\spending\\2026-12.jsonl
    {"t": 1766050000.0, "k": "task", "m": "gemini:gemini-4-hydrogen", "usd": 0.0021, "in": 1200, "out": 90, "est": true}
    {"t": 1766050100.0, "k": "conversation", "m": "gemini-live:gemini-4-live", "usd": 0.012, "c": 1766050012, "est": true}

``c`` is the time the conversation the call belongs to started (``set_conversation``), so the
spending window can add up each conversation and its length; lines from before 0.5.4 have none.

The ledger holds amounts, model names and token counts only: never what was said, typed or
seen. One file per calendar month keeps reading cheap (only the current month is read to add
up today and this month). Amounts are estimates from the price tables in the code (see
``voxling.brain.prices``), not the provider's bill. Models on this PC cost nothing and are not
written down.

Limits (``Settings.spend_limit_*``, 0 = none) apply to one conversation, one calendar day and one
calendar month, in the PC's local time. ``Watch`` follows one paid activity (a conversation or a
typed task): every charge recorded while it is open counts toward it, and it says once when 80%
of a limit is reached ("warn") and once when it is reached ("over"). ``blocked`` says whether a
new paid activity may start at all.

Limits fail closed: when a day or month limit is set and this month's ledger cannot be read,
``blocked`` raises ``LedgerUnreadable`` and the caller starts nothing paid (``unreadable_words``
says so). A ``Watch`` already running then counts what its own activity spent toward the day and
month limits, so the work in progress still stops at a limit it alone reaches.

Imports nothing heavy (no Qt, no providers): any module may record a charge.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

log = logging.getLogger("voxling.spending")

WARN_AT = 0.8  # the share of a limit at which Voxling says so, once
KINDS: tuple[str, ...] = ("conversation", "task", "screen", "check", "image", "voice")
PERIODS: tuple[str, ...] = ("conversation", "day", "month")
MAX_LIMIT_USD = 10_000.0
RAISE_STEP_MAX_USD = 5.0  # at a conversation's limit, Voxling offers to double it, by this much at most



class LedgerUnreadable(OSError):
    """This month's spending record exists but could not be read, so what was spent is not known."""


# What a paid call is for, when its caller says so (``spend_kind``). Unset: a typed task.
_KIND: contextvars.ContextVar[str] = contextvars.ContextVar("voxling_spend_kind", default="")
# When the conversation a paid call belongs to started (epoch seconds; 0: none), set by the conversation.
_CONVERSATION: contextvars.ContextVar[float] = contextvars.ContextVar("voxling_spend_conversation", default=0.0)


def set_conversation(started: float) -> None:
    """Mark every paid call made from here on in this task (and the tasks it starts) as part of the
    conversation that started at ``started`` (wall-clock epoch seconds; 0 for none)."""
    try:
        started = float(started)
    except (TypeError, ValueError):
        started = 0.0
    _CONVERSATION.set(started if math.isfinite(started) and started > 0 else 0.0)


def current_conversation() -> float:
    return _CONVERSATION.get()


def current_kind(default: str = "task") -> str:
    return _KIND.get() or default


def set_kind(kind: str) -> None:
    """Mark every paid call made from here on in this task (and the tasks it starts) as ``kind``."""
    _KIND.set(kind)


def set_kind_token(kind: str) -> contextvars.Token:
    """Like ``set_kind``, undone by ``reset_kind(token)``."""
    return _KIND.set(kind)


def reset_kind(token: contextvars.Token) -> None:
    try:
        _KIND.reset(token)
    except ValueError:
        pass  # reset from another context: nothing to undo there


@contextlib.contextmanager
def spend_kind(kind: str) -> Iterator[None]:
    """``with spend_kind("screen"):`` the calls made inside are booked as screen work."""
    token = _KIND.set(kind)
    try:
        yield
    finally:
        _KIND.reset(token)


def money(usd: float) -> str:
    """``0.042`` -> ``"$0.04"``; under a cent -> ``"< $0.01"``; zero -> ``"$0.00"``. Never negative."""
    try:
        usd = max(0.0, float(usd))
    except (TypeError, ValueError):
        usd = 0.0
    if not math.isfinite(usd):
        usd = 0.0
    if usd == 0:
        return "$0.00"
    if usd < 0.005:
        return "< $0.01"
    if usd >= 1000:
        return f"${usd:,.0f}"
    return f"${usd:,.2f}"


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _month(ts: float) -> str:
    return time.strftime("%Y-%m", time.localtime(ts))


@dataclass(frozen=True)
class Charge:
    """One paid call. ``usd`` is an estimate unless ``estimate`` is False."""

    at: float
    kind: str
    model: str
    usd: float
    tokens_in: int = 0
    tokens_out: int = 0
    estimate: bool = True
    conversation: float = 0.0  # when the conversation this call belongs to started; 0: none known

    def line(self) -> str:
        row: dict[str, Any] = {"t": round(self.at, 3), "k": self.kind, "m": self.model, "usd": round(self.usd, 6)}
        if self.tokens_in:
            row["in"] = self.tokens_in
        if self.tokens_out:
            row["out"] = self.tokens_out
        if self.conversation:
            row["c"] = round(self.conversation, 3)
        row["est"] = self.estimate
        return json.dumps(row, separators=(",", ":"), ensure_ascii=True)

    @staticmethod
    def parse(text: str) -> "Charge | None":
        try:
            row = json.loads(text)
            usd = float(row["usd"])
            at = float(row["t"])
        except (ValueError, KeyError, TypeError):
            return None
        if not isinstance(row, dict) or not math.isfinite(usd) or not math.isfinite(at) or usd < 0:
            return None
        kind = str(row.get("k") or "task")
        return Charge(at=at, kind=kind if kind in KINDS else "task", model=str(row.get("m") or "")[:120], usd=usd,
                      tokens_in=_int(row.get("in")), tokens_out=_int(row.get("out")), estimate=bool(row.get("est", True)),
                      conversation=_epoch(row.get("c")))


def _epoch(value: Any) -> float:
    try:
        v = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) and v > 0 else 0.0


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


@dataclass
class Summary:
    """What was spent today and this month, and this month by kind."""

    today: float = 0.0
    month: float = 0.0
    by_kind: dict[str, float] = field(default_factory=dict)
    calls: int = 0  # this month


class Ledger:
    """The local record of paid calls. Thread-safe; any thread may record."""

    def __init__(self, folder: Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self._folder = folder
        self.clock = clock
        self._lock = threading.RLock()
        self._month = ""  # the month held in memory
        self._month_folder: Path | None = None
        self._charges: list[Charge] = []
        self._listeners: list[Callable[[Charge], None]] = []
        self.warned: set[str] = set()  # "day:2026-12-18", "month:2026-12": said once per period
        self.unreadable = False  # the last read of a month's file failed (it is read again next time)

    # -- where

    @property
    def folder(self) -> Path:
        if self._folder is not None:
            return self._folder
        from .config import data_dir

        return data_dir() / "spending"

    def path_for(self, month: str) -> Path:
        return self.folder / f"{month}.jsonl"

    # -- reading

    def _load(self, month: str) -> None:
        """Hold ``month``'s charges in memory (read once; kept up to date by ``record``)."""
        folder = self.folder
        if month == self._month and folder == self._month_folder:
            return
        charges: list[Charge] = []
        try:
            with open(self.path_for(month), encoding="utf-8", errors="replace") as f:
                for text in f:
                    c = Charge.parse(text)
                    if c is not None:
                        charges.append(c)
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("the spending ledger could not be read", exc_info=True)
            # Not held: what was spent is unknown, so ``spent(strict=True)`` refuses and the next call reads again.
            self._month, self._month_folder, self._charges = "", None, []
            self.unreadable = True
            return
        self.unreadable = False
        self._month, self._month_folder, self._charges = month, folder, charges

    def charges(self, now: float | None = None) -> list[Charge]:
        """This month's charges, oldest first."""
        now = self.clock() if now is None else now
        with self._lock:
            self._load(_month(now))
            return list(self._charges)

    def spent(self, period: str, now: float | None = None, *, strict: bool = False) -> float:
        """What was spent in the calendar ``period`` ("day" or "month") that holds ``now``.

        ``strict``: raise ``LedgerUnreadable`` when the month's file could not be read, instead of
        counting nothing."""
        now = self.clock() if now is None else now
        day, month = _day(now), _month(now)
        with self._lock:
            self._load(month)
            if strict and self.unreadable:
                raise LedgerUnreadable(f"the spending record for {month} could not be read")
            if period == "month":
                return sum(c.usd for c in self._charges)
            return sum(c.usd for c in self._charges if _day(c.at) == day)

    def summary(self, now: float | None = None) -> Summary:
        now = self.clock() if now is None else now
        day = _day(now)
        out = Summary()
        for c in self.charges(now):
            out.month += c.usd
            out.calls += 1
            out.by_kind[c.kind] = out.by_kind.get(c.kind, 0.0) + c.usd
            if _day(c.at) == day:
                out.today += c.usd
        return out

    # -- writing

    def record(self, kind: str, model: str, usd: float, *, tokens_in: int = 0, tokens_out: int = 0,
               estimate: bool = True, conversation: float | None = None) -> Charge | None:
        """Write one paid call down. A call that cost nothing is not written. Never raises.
        ``conversation`` None: the conversation the caller's context belongs to (``set_conversation``)."""
        try:
            usd = float(usd)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(usd) or usd <= 0:
            return None
        charge = Charge(at=self.clock(), kind=kind if kind in KINDS else "task", model=str(model or "")[:120],
                        usd=usd, tokens_in=_int(tokens_in), tokens_out=_int(tokens_out), estimate=bool(estimate),
                        conversation=_epoch(current_conversation() if conversation is None else conversation))
        month = _month(charge.at)
        with self._lock:
            self._load(month)
            self._charges.append(charge)
            try:
                folder = self.folder
                folder.mkdir(parents=True, exist_ok=True)
                with open(self.path_for(month), "a", encoding="utf-8") as f:
                    f.write(charge.line() + "\n")
            except OSError:
                log.warning("the spending ledger could not be written", exc_info=True)
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(charge)
            except Exception:
                log.warning("a spending listener failed", exc_info=True)
        return charge

    def listen(self, fn: Callable[[Charge], None]) -> None:
        with self._lock:
            self._listeners.append(fn)

    def unlisten(self, fn: Callable[[Charge], None]) -> None:
        with self._lock:
            try:
                self._listeners.remove(fn)
            except ValueError:
                pass


# --------------------------------------------------------------------------- the shared ledger

_shared: Ledger | None = None
_shared_lock = threading.Lock()


def ledger() -> Ledger:
    """The ledger every part of Voxling records into (in the data folder)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = Ledger()
        return _shared


def use_ledger(new: Ledger | None) -> Ledger | None:
    """Replace the shared ledger (tests); returns the old one. ``None``: a fresh one on next use."""
    global _shared
    with _shared_lock:
        old, _shared = _shared, new
        return old


def record(kind: str | None, model: str, usd: float, **kw: Any) -> Charge | None:
    """Record a paid call in the shared ledger. ``kind`` None: what the caller's context says."""
    try:
        return ledger().record(kind or current_kind(), model, usd, **kw)
    except Exception:
        log.warning("recording a charge failed", exc_info=True)
        return None


# --------------------------------------------------------------------------- limits


@dataclass(frozen=True)
class Limits:
    """USD; 0 means no limit."""

    conversation: float = 0.0
    day: float = 0.0
    month: float = 0.0

    @classmethod
    def from_settings(cls, settings: Any) -> "Limits":
        def get(name: str) -> float:
            try:
                v = float(getattr(settings, name, 0.0) or 0.0)
            except (TypeError, ValueError):
                return 0.0
            return v if math.isfinite(v) and v > 0 else 0.0

        return cls(get("spend_limit_conversation"), get("spend_limit_day"), get("spend_limit_month"))

    def of(self, period: str) -> float:
        return float(getattr(self, period, 0.0))


@dataclass(frozen=True)
class Status:
    """Where spending stands against one limit. ``level``: ok | warn | over."""

    level: str
    period: str = ""  # conversation | day | month
    limit: float = 0.0
    spent: float = 0.0


OK = Status("ok")


def status_of(period: str, limit: float, spent: float) -> Status:
    if limit <= 0:
        return Status("ok", period, 0.0, spent)
    if spent >= limit - 1e-9:
        return Status("over", period, limit, spent)
    if spent >= WARN_AT * limit - 1e-9:
        return Status("warn", period, limit, spent)
    return Status("ok", period, limit, spent)


_RANK = {"ok": 0, "warn": 1, "over": 2}


def worst(*statuses: Status) -> Status:
    """The most serious; between equals the longer period (a month outranks a day)."""
    best = OK
    order = {"conversation": 0, "day": 1, "month": 2, "": -1}
    for s in statuses:
        if (_RANK[s.level], order.get(s.period, 0)) > (_RANK[best.level], order.get(best.period, -1)):
            best = s
    return best if best.level != "ok" else OK


def blocked(settings: Any, book: Ledger | None = None, now: float | None = None) -> Status | None:
    """The day or month limit that is used up, or None: may a new paid conversation or task start?

    Raises (``LedgerUnreadable`` or whatever else went wrong) when a day or month limit is set and
    what was spent cannot be known: the caller must then start nothing paid. With no day or month
    limit the ledger is not read."""
    limits = Limits.from_settings(settings)
    if limits.day <= 0 and limits.month <= 0:
        return None
    book = book or ledger()
    s = worst(status_of("day", limits.day, book.spent("day", now, strict=True)),
              status_of("month", limits.month, book.spent("month", now, strict=True)))
    return s if s.level == "over" else None


class Watch:
    """One paid activity (a conversation or a typed task) against the limits.

    Every charge recorded in ``book`` while the watch is open counts toward ``spent``. ``take``
    hands out, once each, the moment a limit reached 80% ("warn") and the moment one was reached
    ("over"); ``notify`` (optional, called on the recording thread) says one is waiting. The
    per-conversation limit applies only to a conversation; day and month to both.
    """

    def __init__(self, settings: Any, *, conversation: bool, book: Ledger | None = None,
                 notify: Callable[[], None] | None = None, own: Callable[[], float] | None = None) -> None:
        self.settings = settings
        self.conversation = conversation
        # The conversation's own cost, counted by the conversation itself (its turns are also booked
        # as "conversation" charges, which ``own`` then replaces in ``total``).
        self.own = own
        self.book = book or ledger()
        self.notify = notify
        self.spent = 0.0
        self.by_kind: dict[str, float] = {}
        self._lock = threading.Lock()
        self._said: set[str] = set()  # "warn:conversation", "over" ...
        self.raised = 0.0  # this conversation's limit, raised by the user for it alone (0: the setting's)
        self._pending: list[Status] = []
        self._open = True
        self._unread_logged = False
        self.book.listen(self._on_charge)

    def close(self) -> None:
        if self._open:
            self._open = False
            self.book.unlisten(self._on_charge)

    def _on_charge(self, charge: Charge) -> None:
        with self._lock:
            if not self._open:
                return
            self.spent += charge.usd
            self.by_kind[charge.kind] = self.by_kind.get(charge.kind, 0.0) + charge.usd
        if self.check() and self.notify is not None:
            try:
                self.notify()
            except Exception:
                log.warning("a spending notification failed", exc_info=True)

    def total(self) -> float:
        """What this activity cost so far."""
        if self.own is None:
            with self._lock:
                return self.spent
        try:
            own = max(0.0, float(self.own()))
        except Exception:
            own = 0.0
        return own + self.side_spent()

    def side_spent(self) -> float:
        """What this activity spent besides the conversation's own turns (checks, screen work, pictures)."""
        with self._lock:
            return sum(v for k, v in self.by_kind.items() if k != "conversation")

    def _period_spent(self, period: str, now: float | None) -> float:
        """What the day or month spent; when the ledger cannot be read, at least what this activity spent."""
        try:
            return self.book.spent(period, now, strict=True)
        except Exception:
            if not self._unread_logged:
                self._unread_logged = True
                log.warning("the spending ledger could not be read; counting this activity's own spending")
            return self.total()

    def status(self, now: float | None = None) -> Status:
        limits = Limits.from_settings(self.settings)
        parts = [status_of("day", limits.day, self._period_spent("day", now)),
                 status_of("month", limits.month, self._period_spent("month", now))]
        if self.conversation:
            # Raised by voice for this conversation; a higher setting (or "No limit") still wins.
            limit = max(self.raised, limits.conversation) if limits.conversation > 0 else 0.0
            parts.append(status_of("conversation", limit, self.total()))
        return worst(*parts)

    def raise_conversation(self, limit: float) -> None:
        """Raise this conversation's limit to ``limit`` for this conversation only (the setting stays).
        Its 80% notice and its end can come again, at the new limit."""
        with self._lock:
            self.raised = max(0.0, float(limit))
            self._said.discard("over")
            self._said.discard("warn:conversation")
            self._pending = [p for p in self._pending if p.period != "conversation"]

    def check(self, now: float | None = None) -> bool:
        """Look at the limits now; True when something new waits for ``take``."""
        s = self.status(now)
        if s.level == "ok":
            return False
        now = self.book.clock() if now is None else now
        with self._lock:
            if "over" in self._said:
                return False
            if s.level == "over":
                self._said.add("over")
                self._pending.append(s)
                return True
            # A warning is said once per conversation for its own limit, once per day or month
            # across Voxling for those.
            key = (f"warn:{s.period}" if s.period == "conversation"
                   else f"{s.period}:{_day(now) if s.period == 'day' else _month(now)}")
            if key in self._said or (s.period != "conversation" and key in self.book.warned):
                return False
            self._said.add(key)
            if s.period != "conversation":
                self.book.warned.add(key)
            self._pending.append(s)
            return True

    def take(self) -> Status | None:
        """The next limit moment to act on, or None."""
        with self._lock:
            return self._pending.pop(0) if self._pending else None


def raise_step(limit: float) -> float:
    """How much a conversation's limit goes up when the user says yes at it: it doubles, by
    ``RAISE_STEP_MAX_USD`` at most, and never past ``MAX_LIMIT_USD`` (0: it can't go up)."""
    try:
        limit = float(limit)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(limit) or limit <= 0:
        return 0.0
    return round(max(0.0, min(limit, RAISE_STEP_MAX_USD, MAX_LIMIT_USD - limit)), 2)


# --------------------------------------------------------------------------- the words


def words(status: Status, *, ending: bool) -> tuple[Any, Any]:
    """(message, hint) for a limit at 80% (``ending`` False) or reached (True). English ``fmt``
    messages: the UI translates them where they are shown."""
    from .text import N_, fmt

    limit, spent = money(status.limit), money(status.spent)
    if ending:
        if status.period == "day":
            return (fmt("Voxling stopped because it reached your daily spending limit of {limit}.", limit=limit),  # tr: {limit} is an amount of money, such as $5.00
                    N_("Paid conversations and tasks start again tomorrow, or when you raise the limit in Settings > Spending."))
        if status.period == "month":
            return (fmt("Voxling stopped because it reached your monthly spending limit of {limit}.", limit=limit),  # tr: {limit} is an amount of money, such as $20.00
                    N_("Paid conversations and tasks start again next month, or when you raise the limit in Settings > Spending."))
        return (fmt("The conversation ended because it reached your spending limit of {limit} for a conversation.", limit=limit),  # tr: {limit} is an amount of money, such as $1.00
                N_("Start a new one whenever you like. You can change the limit in Settings > Spending."))
    if status.period == "day":
        return (fmt("Voxling has spent about {spent} today, most of your daily limit of {limit}.", spent=spent, limit=limit),  # tr: {spent} and {limit} are amounts of money, such as $4.00 and $5.00
                N_("At the limit, Voxling stops paid conversations and tasks until tomorrow."))
    if status.period == "month":
        return (fmt("Voxling has spent about {spent} this month, most of your monthly limit of {limit}.", spent=spent, limit=limit),  # tr: {spent} and {limit} are amounts of money, such as $16.00 and $20.00
                N_("At the limit, Voxling stops paid conversations and tasks until next month."))
    return (fmt("This conversation has cost about {spent}, most of its limit of {limit}.", spent=spent, limit=limit),  # tr: {spent} and {limit} are amounts of money, such as $0.80 and $1.00
            N_("At the limit, Voxling asks whether to raise it for this conversation."))


def raise_words(status: Status, step: float) -> tuple[Any, Any]:
    """(question, detail) at a conversation's limit, asked aloud and on the pill by the orb."""
    from .text import fmt

    return (fmt("You've reached your {limit} limit for this conversation.", limit=money(status.limit)),  # tr: asked aloud and by the orb; {limit} is an amount of money, such as $1.00
            fmt("Raise it by {step} and keep going?", step=money(step)))  # tr: follows "You've reached your $1.00 limit for this conversation."; {step} is an amount of money, such as $1.00


def raised_words(limit: float) -> tuple[Any, Any]:
    """(message, hint) once the user raised a conversation's limit."""
    from .text import N_, fmt

    return (fmt("This conversation's limit is now {limit}.", limit=money(limit)),  # tr: {limit} is an amount of money, such as $2.00
            N_("Only for this conversation. Your limits in Settings > Spending stay as they are."))


def blocked_words(status: Status) -> tuple[Any, Any]:
    """(message, hint) when a new paid conversation or task may not start."""
    from .text import N_, fmt

    limit = money(status.limit)
    if status.period == "month":
        return (fmt("Voxling reached your monthly spending limit of {limit}, so it does not start anything paid.", limit=limit),  # tr: {limit} is an amount of money, such as $20.00
                N_("Raise the limit in Settings > Spending, or wait until next month. Models on this PC still work."))
    return (fmt("Voxling reached your daily spending limit of {limit}, so it does not start anything paid.", limit=limit),  # tr: {limit} is an amount of money, such as $5.00
            N_("Raise the limit in Settings > Spending, or wait until tomorrow. Models on this PC still work."))


def unreadable_words() -> tuple[Any, Any]:
    """(message, hint) when a new paid conversation or task may not start because the spending record
    could not be read (limits fail closed)."""
    from .text import N_

    return (N_("Voxling couldn't read today's spending, so nothing paid starts."),  # tr: a notice when the record of what Voxling spent cannot be read
            N_("Try again, or check Settings > Spending. Models on this PC still work."))  # tr: under "Voxling couldn't read today's spending"


def sanitize_limit(value: Any) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(v) or v <= 0:
        return 0.0
    return round(min(v, MAX_LIMIT_USD), 2)
