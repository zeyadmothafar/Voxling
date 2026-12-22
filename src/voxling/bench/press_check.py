"""How often the quick step of a screen job is right, how sure it is, how fast, and what it costs.

    python -m voxling.bench.press_check --repeat 2 --out press.json

Asks the decision model about every labelled case of ``voxling.bench.press_cases`` exactly as a screen job does
(``voxling.brain.fast_press``) and prints, for each threshold, how many steps it would have taken and how many of those
were wrong. A wrong press is what counts: a step it leaves to the screen model only costs time.

Costs about 2 cents of the user's saved Gemini key a round. Never looks at the real screen.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

AT = (0.5, 0.7, 0.8, 0.85, 0.9, 0.93, 0.95, 0.97, 0.99)


async def ask(cases: list, repeat: int, backend: Any, *, at_once: int = 8) -> list[dict]:
    from ..brain.fast_press import OTHER, Presser, leave_to_model, press_for, questions, request, small_jpeg

    gate = asyncio.Semaphore(at_once)

    async def one(case: Any, rep: int) -> dict:
        _lines, ids = case.worker.controls(case.shot)
        options = case.worker.options(case.shot, ids)
        row = {"case": case.id, "run": rep + 1, "job": case.job, "right": list(case.right), "finished": case.done,
               "steps": len(case.history), "options": len(options)}
        if not options:  # nothing to press: the worker does not ask
            return dict(row, choice="", name="", sure=0.0, ok=True, asked=False, seconds=0.0)
        async with gate:
            t = time.perf_counter()
            got = await backend.ask(small_jpeg(case.shot.image), request(case.job, case.history), questions(options))
            seconds = time.perf_counter() - t
        a, d = got["next"], got.get("done")
        e = ids.get(a.choice or "")
        name = "" if a.choice in (OTHER, None) else e.name if e is not None else "?"
        pick = Presser(None, sure_at=0.0).read(got, ids)
        return dict(row, choice=a.choice, name=name, sure=round(a.probabilities.get(a.choice, a.confidence), 3),
                    ok=case.ok(None if a.choice in (OTHER, None) else name), asked=True, seconds=round(seconds, 2),
                    p_done=None if d is None or d.yes is None else round(d.yes, 3), why=pick.why,
                    p_told=round(got["told"].yes, 3) if got.get("told") is not None else None,
                    presses=bool(e is not None and press_for(e) and not leave_to_model(e)))

    return list(await asyncio.gather(*(one(c, r) for r in range(repeat) for c in cases)))


def summary(rows: list[dict]) -> str:
    asked = [r for r in rows if r["asked"]]
    a_press = [r for r in asked if not {"none", "done"} & set(r["right"])]
    none = [r for r in asked if set(r["right"]) <= {"none", "done"}]
    lines = [f"{len(rows)} answers wanted, {len(asked)} asked; one press is right in {len(a_press)}, none in {len(none)}",
             f"{'sure at':>8} {'pressed':>8} {'right':>6} {'WRONG':>6} {'of the plain steps':>19}"]
    for at in AT:
        took = [r for r in asked if r["name"] and r["presses"] and r["sure"] >= at]
        lines.append(f"{at:8.2f} {len(took):8} {sum(r['ok'] for r in took):6} {sum(not r['ok'] for r in took):6} "
                     f"{sum(r['ok'] and r in a_press for r in took) / max(1, len(a_press)):19.0%}")
    lines.append("'finished' said (P >= x): right / wrong of all asked, of " + str(sum(r["finished"] for r in asked)))
    for at in (0.5, 0.8, 0.9, 0.95, 0.98):
        said = [r for r in asked if (r.get("p_done") or 0) >= at and not r["name"]]
        lines.append(f"{at:8.2f} {sum(r['finished'] for r in said):4} / {sum(not r['finished'] for r in said)}")
    secs = sorted(r["seconds"] for r in asked)
    if secs:
        lines.append(f"seconds: median {statistics.median(secs):.2f}, 90% under {secs[int(len(secs) * 0.9)]:.2f}, "
                     f"most {secs[-1]:.2f}")
    for r in asked:
        if not r["ok"] and r["name"]:
            lines.append(f"  not right: {r['case']:12} {r['sure']:.2f} {r['name'][:44]!r:46} for {r['job'][:60]!r} "
                         f"after {r['steps']} steps (right: {', '.join(r['right'])[:60]})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m voxling.bench.press_check")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--cases", default="", help="only the cases whose id matches this pattern")
    ap.add_argument("--resolution", default="", choices=("", "low", "medium", "high"), help="of the picture (Google)")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "voxling-bench" / "press-check.json"))
    args = ap.parse_args(argv)
    home = tempfile.mkdtemp(prefix="voxling-press-check-")
    os.environ["VOXLING_HOME"] = home  # the run's spending ledger and settings stay out of the user's own
    from ..brain.decide import decision_backend
    from ..core import spending
    from ..core.config import Settings
    from ..win.credentials import CredentialStore
    from .press_cases import build

    book = spending.Ledger(folder=Path(home) / "spending")
    spending.use_ledger(book)
    settings = Settings()
    settings.decider = "google"
    backend = decision_backend(settings, CredentialStore())
    if args.resolution and hasattr(backend, "resolution"):
        backend.resolution = args.resolution
    rows = asyncio.run(ask(build(args.cases), args.repeat, backend))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(summary(rows))
    print(f"cost ${sum(c.usd for c in book.charges()):.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
