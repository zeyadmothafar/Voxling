"""Medians and 90th percentiles of Voxling's ``request timing:`` log lines, over all days and per day.

Usage (from the repository folder)::

    python scripts/request_times.py                 # reads %LOCALAPPDATA%\\Voxling\\voxling.log
    python scripts/request_times.py path\\to\\voxling.log
    python scripts/request_times.py --jobs 2026-12-24   # where each job's seconds went that day

The rotated logs next to it (``voxling.log.1``, ``voxling.log.2``) are read too, oldest first. Only the
timing lines are read; nothing else in the log is printed. Each line holds times and counts only (see
``src/voxling/brain/live/timing.py`` for what every field means). The 90th percentile is the nearest-rank
one: the smallest value that at least 90% of the requests are at or under.

``--jobs`` prints one row per job handed to the worker (``task`` with op delegate), worked out from the lines every
version writes (the hand-over, each step with its seconds, a check, the worker's last line): the wait before the
worker's model was asked (reading the window in front), its first reply, the steps themselves, its replies between
them, the wait after the last step, and a check of the screen. Only times, counts and skill names are printed.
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


_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}):(\d{2}):(\d{2}),(\d{3}) \S+ (\S+): (.*)$")
_STEP = re.compile(r"live tool (skill|act|screen_job|look|find|check): (?:.*?, )?(\d+\.\d+) s, (ok|failed)")
_SKILL = re.compile(r"live tool skill: ([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*), ")
_WORKER = re.compile(r"job worker: (\w+) \((\w+)\), (\d+) steps, (\d+) calls, (\d+\.\d+) s, ~\$(\d+\.\d+) "
                     r"\((\d+) of (\d+) input tokens cached\)")
_CHECK = re.compile(r"check: (?:yes|no|unsure) in (\d+\.\d+) s")
# Written right after the worker's last line since 24 Dec 2026 (timing.JOB_PREFIX): why no reply of the model was waited
# for at the job's start or end (quick: named, declared), and requests sent a second time (hedges).
_JOB_TIMING = re.compile(r"job timing: (.*)$")


def jobs(paths: list[Path], day: str = "") -> list[dict]:
    """One dict per worker job: when it was handed over and where its seconds went."""
    out: list[dict] = []
    job: dict | None = None
    joined = False
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as f:
            for raw in f:
                m = _STAMP.match(raw.rstrip("\r\n"))
                if not m or (day and m.group(1) != day):
                    continue
                t = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4)) + int(m.group(5)) / 1000
                logger, text = m.group(6), m.group(7)
                if not logger.endswith(("live.tools", "live")):
                    continue
                if text.startswith("live: a request joined the running job"):
                    joined = True
                    continue
                if text.startswith("live tool task: op delegate"):
                    if joined or job is not None:
                        joined = False  # more words for the job that runs, not a job of its own
                        continue
                    job = {"day": m.group(1), "at": f"{m.group(2)}:{m.group(3)}:{m.group(4)}", "t0": t, "steps": [],
                           "check_s": 0.0}
                    continue
                if job is not None and text.startswith(("live tool task: op stop", "live stopped:")):
                    # Stopped by the user, or the conversation ended: the worker writes no last line for it.
                    steps = [x for x in job["steps"] if x[0] >= job["t0"] - 0.05]
                    first = min((a for a, _b, _n in steps), default=None)
                    out.append({"day": job["day"], "at": job["at"], "end": "stopped", "steps": len(steps), "calls": 0,
                                "usd": 0.0, "cached": 0, "input": 0, "first_skill": steps[0][2] if steps else "-",
                                "quick": "-", "hedges": 0,
                                "before_s": None, "first_reply_s": None,
                                "first_step_s": None if first is None else max(0.0, first - job["t0"]),
                                "steps_s": sum(b - a for a, b, _n in steps), "check_s": job["check_s"], "tail_s": None,
                                "between_s": None, "total_s": t - job["t0"]})
                    job = None
                    continue
                timed = _JOB_TIMING.search(text)
                if timed and job is None and out:
                    fields = dict(pair.split("=", 1) for pair in timed.group(1).split() if "=" in pair)
                    out[-1]["quick"] = fields.get("quick", "-")
                    out[-1]["hedges"] = int(fields.get("hedges", "0") or 0) if fields.get("hedges", "0").isdigit() else 0
                    continue
                if job is None:
                    continue
                step = _STEP.search(text)
                if step and step.group(1) != "check":
                    took = float(step.group(2))
                    name = _SKILL.search(text)
                    job["steps"].append((t - took, t, name.group(1) if name else step.group(1)))
                    job["steps"].sort()
                    continue
                check = _CHECK.search(text)
                if check:
                    job["check_s"] += float(check.group(1))
                    continue
                end = _WORKER.search(text)
                if end:
                    ran = float(end.group(5))
                    steps = [x for x in job["steps"] if x[0] >= job["t0"] - 0.05]
                    first = min((a for a, _b, _n in steps), default=None)
                    last = max((b for _a, b, _n in steps), default=None)
                    busy = sum(b - a for a, b, _n in steps)
                    start = t - ran  # when the worker began (after the window in front was read)
                    row = {"day": job["day"], "at": job["at"], "end": end.group(2), "steps": len(steps),
                           "calls": int(end.group(4)), "usd": float(end.group(6)),
                           "cached": int(end.group(7)), "input": int(end.group(8)),
                           "first_skill": steps[0][2] if steps else "-", "quick": "-", "hedges": 0,
                           "before_s": max(0.0, start - job["t0"]),
                           "first_reply_s": None if first is None else max(0.0, first - start),
                           "first_step_s": None if first is None else max(0.0, first - job["t0"]),
                           "steps_s": busy, "check_s": job["check_s"],
                           "tail_s": None if last is None else max(0.0, t - last - job["check_s"]),
                           "total_s": t - job["t0"]}
                    between = row["total_s"] - row["before_s"] - (row["first_reply_s"] or 0.0) - busy - job["check_s"] - (
                        row["tail_s"] or 0.0)
                    row["between_s"] = max(0.0, between)
                    out.append(row)
                    job = None
    return out


def print_jobs(rows: list[dict]) -> None:
    def n(v: float | None) -> str:
        return "     -" if v is None else f"{v:6.1f}"

    print("Jobs handed to the worker (seconds). before: until its model was asked; first reply: until the first step "
          "was known; between: its replies between steps; tail: after the last step, without the check.")
    print(f"{'day':<11}{'at':<10}{'end':<13}{'first skill':<26}{'before':>7}{'first':>7}{'=wait':>7}{'steps':>7}"
          f"{'betw.':>7}{'tail':>7}{'check':>7}{'total':>7}{'calls':>6}{'$':>8}  quick")
    for r in rows:
        print(f"{r['day']:<11}{r['at']:<10}{r['end']:<13}{r['first_skill'][:25]:<26}{n(r['before_s'])} {n(r['first_reply_s'])} "
              f"{n(r['first_step_s'])} {n(r['steps_s'])} {n(r['between_s'])} {n(r['tail_s'])} {n(r['check_s'])} "
              f"{n(r['total_s'])}{r['calls']:>6}{r['usd']:>8.4f}  {r.get('quick', '-')}"
              + (f" (sent twice: {r['hedges']})" if r.get("hedges") else ""))
    for key, label in (("before_s", "before the model was asked"), ("first_reply_s", "its first reply"),
                       ("first_step_s", "hand-over to first step"), ("tail_s", "after the last step"),
                       ("check_s", "check of the screen (when there was one)")):
        vals = [r[key] for r in rows if r[key] is not None and (key != "check_s" or r[key] > 0)]
        if vals:
            print(f"  {label}: n {len(vals)}, median {statistics.median(vals):.1f} s, longest {max(vals):.1f} s")
    if rows:
        print(f"  worker cost: ${sum(r['usd'] for r in rows):.3f} in {len(rows)} jobs")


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
    parser.add_argument("--jobs", nargs="?", const="", default=None, metavar="DAY",
                        help="one row per worker job (of that day, YYYY-MM-DD; all days when none is given)")
    args = parser.parse_args(argv)
    path = args.log or default_log()
    paths = log_files(path)
    if args.jobs is not None:
        print_jobs(jobs(paths, args.jobs))
        return 0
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
