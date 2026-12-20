"""What the spending window shows, added up from the local spending ledger (``core.spending``).

A *view* is one stretch of days: this month, the last 30 days, or an earlier month that has a file
in the ledger folder. ``report(view)`` adds it up once: what each day cost, what it went on (kind),
which service and model, each conversation (its start, length and cost), and the plain numbers
built on those (a day on average, a conversation, an hour of conversation, an estimate for the
month's end).

Speed: each month's file is read once and read again only when it changed (its size or time), and
a view's report is kept until a file under it changes or the day turns, so a year of records costs
one read per month and then nothing.

Conversations: a charge carries ``conversation`` (when its conversation started) since 0.5.4; for
older lines, conversation turns closer than ``CONVERSATION_GAP_S`` are taken as one conversation.

Nothing here is the bill: the amounts are the ledger's estimates. Imports nothing heavy (no Qt).
"""
from __future__ import annotations

import calendar
import csv
import io
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from .spending import Charge, ledger

CONVERSATION_GAP_S = 300.0  # older lines: a pause this long between turns starts a new conversation
LAST_DAYS = 30
MIN_RATE_SECONDS = 120.0  # an hour's cost is only worked out from at least this much conversation
_MONTH_FILE = re.compile(r"^(\d{4})-(\d{2})\.jsonl$")

# The services behind a ledger's model names ("gemini-live:gemini-4-live" -> Google). Brand names: not translated.
SERVICE_NAMES: dict[str, str] = {
    "gemini": "Google", "gemini-live": "Google", "google": "Google",
    "openai": "OpenAI", "openai-realtime": "OpenAI", "openai-live": "OpenAI",
    "anthropic": "Anthropic", "groq": "Groq", "openrouter": "OpenRouter", "xai": "xAI", "grok": "xAI",
}


def service_of(model: str) -> tuple[str, str]:
    """``"gemini-live:gemini-4-live"`` -> ``("Google", "gemini-4-live")``. An unknown vendor keeps its own
    name; a model without a vendor has the service ``""``."""
    vendor, sep, name = (model or "").partition(":")
    if not sep:
        return "", vendor.strip()
    vendor = vendor.strip().lower()
    return SERVICE_NAMES.get(vendor, SERVICE_NAMES.get(vendor.split("-")[0], vendor)), name.strip()


# --------------------------------------------------------------------------- reading, once


class MonthCache:
    """Each month file's charges, read again only when the file's size or time changed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._files: dict[Path, tuple[tuple[int, int], tuple[Charge, ...]]] = {}
        self.reads = 0  # how many times a file was really read (tests)

    def stamp(self, path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def charges(self, path: Path) -> tuple[Charge, ...]:
        stamp = self.stamp(path)
        if stamp is None:
            return ()
        with self._lock:
            hit = self._files.get(path)
            if hit is not None and hit[0] == stamp:
                return hit[1]
        out: list[Charge] = []
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for text in f:
                    c = Charge.parse(text)
                    if c is not None:
                        out.append(c)
        except OSError:
            return ()
        out.sort(key=lambda c: c.at)
        charges = tuple(out)
        with self._lock:
            self._files[path] = (stamp, charges)
            self.reads += 1
        return charges

    def clear(self) -> None:
        with self._lock:
            self._files.clear()


_months = MonthCache()


def month_cache() -> MonthCache:
    return _months


def _folder(folder: Path | None) -> Path:
    return Path(folder) if folder is not None else ledger().folder


def months_on_disk(folder: Path | None = None) -> list[str]:
    """The months that have a ledger file ("2026-12"), newest first."""
    try:
        names = [p.name for p in _folder(folder).iterdir()]
    except OSError:
        return []
    found = []
    for name in names:
        m = _MONTH_FILE.match(name)
        if m and 1 <= int(m.group(2)) <= 12:
            found.append(f"{m.group(1)}-{m.group(2)}")
    return sorted(set(found), reverse=True)


# --------------------------------------------------------------------------- views


@dataclass(frozen=True)
class View:
    """``kind`` "month" (``month`` "2026-12") or "last30" (the 30 days to today)."""

    kind: str
    month: str = ""

    @property
    def id(self) -> str:
        return f"month:{self.month}" if self.kind == "month" else self.kind


def _today(now: float) -> date:
    return datetime.fromtimestamp(now).date()


def this_month(now: float | None = None) -> View:
    return View("month", _today(time.time() if now is None else now).strftime("%Y-%m"))


def views(folder: Path | None = None, now: float | None = None) -> list[View]:
    """This month, the last 30 days, then each earlier month that has a record, newest first."""
    current = this_month(now)
    earlier = [View("month", m) for m in months_on_disk(folder) if m < current.month]
    return [current, View("last30"), *earlier]


def _month_bounds(month: str) -> tuple[date, date]:
    year, mon = (int(x) for x in month.split("-"))
    return date(year, mon, 1), date(year, mon, calendar.monthrange(year, mon)[1])


def _months_between(first: date, last: date) -> list[str]:
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


# --------------------------------------------------------------------------- the report


@dataclass(frozen=True)
class Day:
    day: date
    usd: float
    ahead: bool = False  # a day of this month still to come


@dataclass(frozen=True)
class Part:
    """One kind, or one service and model, of the money: ``share`` of the report's total (0..1)."""

    key: str
    usd: float
    share: float
    service: str = ""  # by model only
    model: str = ""


@dataclass(frozen=True)
class Conversation:
    started: float  # epoch seconds
    seconds: float  # from its start to its last paid turn
    usd: float  # everything booked to it: its turns, and the checks, screen work and pictures inside it
    calls: int = 0


@dataclass
class Report:
    view: View
    first: date
    last: date
    today: date
    days: list[Day] = field(default_factory=list)
    total: float = 0.0
    today_usd: float = 0.0
    calls: int = 0
    by_kind: list[Part] = field(default_factory=list)
    by_model: list[Part] = field(default_factory=list)
    conversations: list[Conversation] = field(default_factory=list)  # costliest first
    charges: tuple[Charge, ...] = ()

    @property
    def current(self) -> bool:
        """The view holds today."""
        return self.first <= self.today <= self.last

    @property
    def elapsed_days(self) -> int:
        """Days of the view that have begun (today counts)."""
        end = min(self.last, self.today) if self.current else self.last
        return max(0, (end - self.first).days + 1)

    @property
    def per_day(self) -> float:
        n = self.elapsed_days
        return self.total / n if n else 0.0

    @property
    def month_end(self) -> float | None:
        """This month only: where the month ends at the pace so far (an estimate). None when it can't be said."""
        if self.view.kind != "month" or not self.current or self.total <= 0:
            return None
        ahead = (self.last - self.today).days
        return self.total + self.per_day * ahead

    @property
    def busiest(self) -> Day | None:
        best = max(self.days, key=lambda d: d.usd, default=None)
        return best if best is not None and best.usd > 0 else None

    @property
    def conversation_seconds(self) -> float:
        return sum(c.seconds for c in self.conversations)

    @property
    def conversation_usd(self) -> float:
        return sum(c.usd for c in self.conversations)

    @property
    def per_conversation(self) -> float | None:
        return self.conversation_usd / len(self.conversations) if self.conversations else None

    @property
    def per_hour(self) -> float | None:
        """What an hour of conversation costs at this view's pace; None with too little to tell."""
        seconds = self.conversation_seconds
        if seconds < MIN_RATE_SECONDS:
            return None
        return self.conversation_usd / (seconds / 3600.0)

    def top_conversations(self, n: int = 5) -> list[Conversation]:
        return self.conversations[:n]

    @property
    def empty(self) -> bool:
        return self.calls == 0


def _conversations(charges: Sequence[Charge]) -> list[Conversation]:
    groups: dict[float, list[Charge]] = {}
    loose: list[Charge] = []
    for c in charges:
        if c.conversation:
            groups.setdefault(c.conversation, []).append(c)
        elif c.kind == "conversation":
            loose.append(c)
    out = []
    for started, members in groups.items():
        last = max(m.at for m in members)
        out.append(Conversation(started, max(0.0, last - started), sum(m.usd for m in members), len(members)))
    run: list[Charge] = []
    for c in sorted(loose, key=lambda c: c.at):
        if run and c.at - run[-1].at > CONVERSATION_GAP_S:
            out.append(Conversation(run[0].at, run[-1].at - run[0].at, sum(m.usd for m in run), len(run)))
            run = []
        run.append(c)
    if run:
        out.append(Conversation(run[0].at, run[-1].at - run[0].at, sum(m.usd for m in run), len(run)))
    out.sort(key=lambda c: (-c.usd, -c.started))
    return out


def build(view: View, charges: Iterable[Charge], now: float | None = None) -> Report:
    """Add up ``charges`` for ``view`` (charges outside its days are left out)."""
    now = time.time() if now is None else now
    today = _today(now)
    if view.kind == "month":
        first, last = _month_bounds(view.month)
    else:
        first, last = today - timedelta(days=LAST_DAYS - 1), today
    rep = Report(view=view, first=first, last=last, today=today)
    per_day: dict[date, float] = {}
    kinds: dict[str, float] = {}
    models: dict[tuple[str, str], float] = {}
    kept: list[Charge] = []
    for c in charges:
        d = datetime.fromtimestamp(c.at).date()
        if d < first or d > last:
            continue
        kept.append(c)
        rep.total += c.usd
        rep.calls += 1
        per_day[d] = per_day.get(d, 0.0) + c.usd
        kinds[c.kind] = kinds.get(c.kind, 0.0) + c.usd
        key = service_of(c.model)
        models[key] = models.get(key, 0.0) + c.usd
        if d == today:
            rep.today_usd += c.usd
    total = rep.total or 1.0
    n = (last - first).days + 1
    rep.days = [Day(first + timedelta(days=i), per_day.get(first + timedelta(days=i), 0.0),
                    ahead=first + timedelta(days=i) > today) for i in range(n)]
    rep.by_kind = [Part(k, v, v / total) for k, v in sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0])) if v > 0]
    rep.by_model = [Part(f"{s}:{m}", v, v / total, service=s, model=m)
                    for (s, m), v in sorted(models.items(), key=lambda kv: (-kv[1], kv[0])) if v > 0]
    rep.charges = tuple(kept)
    rep.conversations = _conversations(kept)
    return rep


class ReportCache:
    """``report(view)``, kept while the files under it and the day stay the same."""

    def __init__(self, months: MonthCache | None = None) -> None:
        self.months = months or _months
        self._lock = threading.Lock()
        self._held: dict[tuple, Report] = {}

    def report(self, view: View, folder: Path | None = None, now: float | None = None) -> Report:
        now = time.time() if now is None else now
        folder = _folder(folder)
        today = _today(now)
        if view.kind == "month":
            first, last = _month_bounds(view.month)
        else:
            first, last = today - timedelta(days=LAST_DAYS - 1), today
        paths = [folder / f"{m}.jsonl" for m in _months_between(first, last)]
        key = (view, str(folder), today, tuple(self.months.stamp(p) for p in paths))
        with self._lock:
            hit = self._held.get(key)
        if hit is not None:
            return hit
        charges: list[Charge] = []
        for p in paths:
            charges.extend(self.months.charges(p))
        rep = build(view, charges, now)
        with self._lock:
            if len(self._held) > 16:
                self._held.clear()
            self._held[key] = rep
        return rep


_reports = ReportCache()


def report(view: View, folder: Path | None = None, now: float | None = None) -> Report:
    return _reports.report(view, folder, now)


# --------------------------------------------------------------------------- for a subscriber


def allowance_shares(by_kind: Sequence[Part], used_share: float,
                     from_service: Mapping[str, float] | None = None) -> list[tuple[str, float]]:
    """What each kind took of the plan's allowance (0..1), costliest first: the service's own split when it
    gives one (``from_service``: kind -> share of the allowance), else this PC's record of the kinds scaled
    to what the service says was used."""
    if from_service:
        pairs = [(k, max(0.0, float(v))) for k, v in from_service.items()]
    else:
        used = max(0.0, min(1.0, used_share))
        pairs = [(p.key, p.share * used) for p in by_kind]
    return sorted(((k, v) for k, v in pairs if v > 0), key=lambda kv: (-kv[1], kv[0]))


# --------------------------------------------------------------------------- export


def _cell(value: object) -> str:
    """Spreadsheets run a cell that starts like a formula: such text starts with an apostrophe instead."""
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def csv_text(charges: Iterable[Charge], headers: Sequence[str], kind_names: Mapping[str, str]) -> str:
    """The charges as comma-separated rows, one per paid call, oldest first. ``headers``: nine column names
    (date, time, what, service, model, estimated cost in dollars, tokens in, tokens out, conversation started)."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow([_cell(h) for h in headers])
    for c in sorted(charges, key=lambda c: c.at):
        when = datetime.fromtimestamp(c.at)
        service, model = service_of(c.model)
        started = datetime.fromtimestamp(c.conversation).strftime("%Y-%m-%d %H:%M:%S") if c.conversation else ""
        w.writerow([when.strftime("%Y-%m-%d"), when.strftime("%H:%M:%S"), _cell(kind_names.get(c.kind, c.kind)),
                    _cell(service), _cell(model), f"{c.usd:.6f}", c.tokens_in, c.tokens_out, started])
    return out.getvalue()


def plan_csv_text(charges: Iterable[Charge], headers: Sequence[str], kind_names: Mapping[str, str],
                  scale: float) -> str:
    """A subscriber's export: no service, no model and no dollars (``core.branding``). ``headers``: six column
    names (date, time, what, share of the allowance in percent, tokens in, tokens out) and a seventh
    (conversation started). ``scale``: the share of the allowance one dollar of the record stands for
    (0: not known, and the share column stays empty)."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow([_cell(h) for h in headers])
    for c in sorted(charges, key=lambda c: c.at):
        when = datetime.fromtimestamp(c.at)
        started = datetime.fromtimestamp(c.conversation).strftime("%Y-%m-%d %H:%M:%S") if c.conversation else ""
        share = f"{c.usd * scale * 100:.4f}" if scale > 0 else ""
        w.writerow([when.strftime("%Y-%m-%d"), when.strftime("%H:%M:%S"), _cell(kind_names.get(c.kind, c.kind)),
                    share, c.tokens_in, c.tokens_out, started])
    return out.getvalue()


def write_csv(path: Path, charges: Iterable[Charge], headers: Sequence[str], kind_names: Mapping[str, str],
              *, plan_scale: float | None = None) -> None:
    """Write ``csv_text`` (``plan_csv_text`` with ``plan_scale``: a subscriber's) with a byte-order mark, so
    Excel reads it as UTF-8."""
    text = (csv_text(charges, headers, kind_names) if plan_scale is None
            else plan_csv_text(charges, headers, kind_names, plan_scale))
    Path(path).write_text(text, encoding="utf-8-sig", newline="")
