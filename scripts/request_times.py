"""Medians and 90th percentiles of Voxling's ``request timing:`` log lines, over all days and per day.

Usage (from the repository folder)::

    python scripts/request_times.py                 # reads %LOCALAPPDATA%\\Voxling\\voxling.log
    python scripts/request_times.py path\\to\\voxling.log

The rotated logs next to it (``voxling.log.1``, ``voxling.log.2``) are read too, oldest first. Only the
timing lines are read; nothing else in the log is printed. Each line holds times and counts only (see
``src/voxling/brain/live/timing.py`` for what every field means). The 90th percentile is the nearest-rank
one: the smallest value that at least 90% of the requests are at or under.
"""
from __future__ import annotations

import argparse
import math
import os
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

PREFIX = "request timing:"
# The line's fields in order (timing.FIELDS); a field this script does not know yet is listed after them.
ORDER = (
    "total_s", "first_audio_s", "first_tool_s", "tools", "failed", "invalid", "retries", "retry_s", "asks",
    "answers", "early_stops", "reminders", "unanswered", "stall_s", "remind_wait_s", "tool_s", "model_s",
    "audio_s", "user_s", "slowest_s",
)
NOT_NUMBERS = frozenset({"id"})  # a number, but not a measurement
WORDS = ("end", "how", "engine", "model", "slowest")  # counted, not averaged
_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T]\S+ \S+ (?:voxling|vayke)\.live: " + re.escape(PREFIX) + r" (.*)$")


def default_log() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Voxling" / "voxling.log"


def log_files(path: Path) -> list[Path]:
    """The log and its rotated copies, oldest first."""
    rotated = sorted((p for p in path.parent.glob(path.name + ".*") if p.suffix[1:].isdigit()),
                     key=lambda p: int(p.suffix[1:]), reverse=True)
    return [p for p in [*rotated, path] if p.is_file()]


def read(paths: list[Path]) -> list[tuple[str, dict[str, str]]]:
    """(day, fields) of every timing line in the files."""
    rows: list[tuple[str, dict[str, str]]] = []
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as f:
            for raw in f:
                m = _LINE.match(raw.rstrip("\r\n"))
                if not m:
                    continue
                fields = {}
                for pair in m.group(2).split():
                    key, sep, value = pair.partition("=")
                    if sep and key:
                        fields[key] = value
                rows.append((m.group(1), fields))
    return rows


def p90(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def _number(value: str) -> float | None:
    try:
        out = float(value)
    except ValueError:
        return None
    return out if math.isfinite(out) else None


def summary(rows: list[dict[str, str]]) -> list[str]:
    numbers: dict[str, list[float]] = defaultdict(list)
    words: dict[str, Counter] = defaultdict(Counter)
    for fields in rows:
        for key, value in fields.items():
            if key in WORDS:
                words[key][value] += 1
            elif key not in NOT_NUMBERS and (n := _number(value)) is not None:
                numbers[key].append(n)
    keys = [k for k in ORDER if k in numbers] + sorted(k for k in numbers if k not in ORDER)
    out = [f"  {'field':<16}{'n':>6}{'median':>10}{'p90':>10}"]
    for key in keys:
        vals = numbers[key]
        out.append(f"  {key:<16}{len(vals):>6}{statistics.median(vals):>10.2f}{p90(vals):>10.2f}")
    for key in WORDS:
        if words[key]:
            counts = ", ".join(f"{w} {c}" for w, c in words[key].most_common(8))
            out.append(f"  {key}: {counts}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("log", nargs="?", type=Path, default=None, help="voxling.log (default: Voxling's own)")
    args = parser.parse_args(argv)
    path = args.log or default_log()
    paths = log_files(path)
    rows = read(paths)
    if not rows:
        print(f"No request timing lines in {path.name} (or its rotated copies).")
        return 0
    days = sorted({day for day, _ in rows})
    print(f"Request timing: {len(rows)} requests, {days[0]} to {days[-1]}, from {len(paths)} log file(s).")
    print()
    print("All days")
    print("\n".join(summary([f for _, f in rows])))
    for day in days:
        mine = [f for d, f in rows if d == day]
        print()
        print(f"{day} ({len(mine)} requests)")
        print("\n".join(summary(mine)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
