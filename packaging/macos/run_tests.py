"""Run the test suite on a Mac, each test file in a process of its own, a few side by side.

A test that crashes or hangs takes down only its own file, and the other files still say what they found. What can only
run on Windows is skipped with its reason (tests/windows_only.py). A file that failed runs once more, alone: some tests
measure time, and a busy runner is slow. The end of the log names every file that needed it. Exit code 1 when anything
failed twice.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(file: Path, reports: Path, limit: float) -> tuple[Path, str, list, float]:
    report = reports / f"{file.stem}.xml"
    began = time.monotonic()
    # macOS names its temporary folder through a link (/var is /private/var); the tests compare whole paths.
    with tempfile.TemporaryDirectory(prefix="voxling-tests-", dir=os.path.realpath(tempfile.gettempdir())) as home:
        env = {**os.environ, "VOXLING_HOME": home, "TMPDIR": os.path.dirname(home), "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8"}
        command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--tb=short",
                   "-o", f"faulthandler_timeout={max(10, limit - 20):.0f}", f"--junitxml={report}", str(file)]
        try:
            done = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=limit)
            code, output = done.returncode, done.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired as exc:
            code, output = "timeout", (exc.stdout or b"").decode("utf-8", "replace")
    cases = []
    if report.is_file():
        for case in ET.parse(report).iter("testcase"):
            kind = next((c.tag for c in case if c.tag in ("failure", "error", "skipped")), "passed")
            why = next((c.get("message") or "" for c in case if c.tag == kind), "")
            cases.append((case.get("name"), kind, why))
    if code not in (0, 1, 5):  # 5: nothing to run; anything else is a crash or a hang, whatever the report says
        cases.append((f"the process ended with {code}", "error", ""))
    return file, output, cases, time.monotonic() - began


def failures(cases: list) -> list:
    return [(name, why) for name, kind, why in cases if kind in ("failure", "error")]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--reports", type=Path, default=ROOT / "build" / "mac-tests")
    parser.add_argument("--part", default="1/1", help="2/3: the second of three equal parts")
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 2)
    parser.add_argument("--limit", type=float, default=300, help="seconds for one file")
    args = parser.parse_args()
    args.reports.mkdir(parents=True, exist_ok=True)
    at, parts = map(int, args.part.split("/"))
    files = (args.files or sorted((ROOT / "tests").glob("test_*.py")))[at - 1::parts]
    totals, skips, bad, again = collections.Counter(), collections.Counter(), [], []

    def tell(file: Path, output: str, cases: list, took: float) -> None:
        count, failed = collections.Counter(kind for _n, kind, _w in cases), failures(cases)
        print(f"{'FAIL' if failed else 'ok  '} {file.name}  {dict(count)}  {took:.0f} s", flush=True)
        if failed:
            (args.reports / f"{file.stem}.log").write_text(output, encoding="utf-8")
            print("\n".join("    " + line for line in output.splitlines()[-60:]), flush=True)

    def add(file: Path, cases: list) -> None:
        totals.update(kind for _n, kind, _w in cases)
        skips.update(why for _n, kind, why in cases if kind == "skipped")
        bad.extend((file.name, name, why) for name, why in failures(cases))

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        for file, output, cases, took in pool.map(lambda f: run(f, args.reports, args.limit), files):
            tell(file, output, cases, took)
            if failures(cases):
                again.append((file, cases))
            else:
                add(file, cases)
    if again:
        print("\nOnce more, alone:")
    for file, _first in again:
        _file, output, cases, took = run(file, args.reports, args.limit)
        tell(file, output, cases, took)
        add(file, cases)
    print("\nSkipped, by reason:")
    for why, n in skips.most_common():
        print(f"  {n:5d}  {why[:200]}")
    if again:
        print("\nFailed the first time, beside other files:")
        for file, first in again:
            for name, why in failures(first):
                print(f"  {file.name}::{name}  {' '.join(why.split())[:160]}")
    print("\nFailed:" if bad else "\nNothing failed.")
    for file, name, why in bad:
        print(f"  {file}::{name}  {' '.join(why.split())[:160]}")
    print(f"\n{len(files)} files: {dict(totals)}")
    return 1 if bad or not totals["passed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
