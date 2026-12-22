"""Probe: how well does the decision model (gemini-decision-2) tell work the user asked for from work they didn't?

    python scripts/asked_probe.py --reps 2 --out asked.json

``brain/live/asked.py`` settles clear cases in code and sends only unclear ones to the decision model. This asks it
about every labelled case of ``tests/asked_cases.py``: the unclear ones as the app does, and the clear ones too, to
see how far the two agree. Words only, no picture. Prints counts, times and each disagreement. Costs well under a
cent a pass on the user's Gemini key (read as the app reads it, never printed).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
os.environ.setdefault("VOXLING_HOME", tempfile.mkdtemp(prefix="voxling-asked-probe-"))
AT_ONCE = 6


async def main_async(args: argparse.Namespace) -> list[dict]:
    from tests.asked_cases import NOT_ASKED, ORDINARY, UNCLEAR
    from voxling.brain.decide import decision_backend
    from voxling.brain.live.asked import Line, judge, question, talk
    from voxling.core.config import Settings
    from voxling.win.credentials import CredentialStore

    backend = decision_backend(Settings(), CredentialStore())
    if backend is None:
        raise SystemExit("no decision model (a Gemini key is needed)")
    cases = ([("unclear", said, job, yes) for said, job, yes in UNCLEAR]
             + [("ordinary", said, job, True) for said, job in ORDINARY]
             + [("not asked", said, job, False) for said, job in NOT_ASKED])
    gate, rows = asyncio.Semaphore(AT_ONCE), []

    async def one(group: str, said: list[str], job: str, want: bool) -> None:
        lines = [Line(text, i * 60.0, "Done. Anything else?" if i else "", i < len(said) - 1) for i, text in enumerate(said)]
        async with gate:
            t = time.perf_counter()
            try:
                a = (await backend.ask(None, talk(job, lines), [question()])).get("asked")
                yes = None if a is None else a.yes
            except Exception as exc:  # noqa: BLE001
                yes, a = None, None
                print("error", type(exc).__name__, flush=True)
            rows.append({"group": group, "said": said[-1], "job": job, "asked": want, "yes": yes,
                         "local": judge(job, lines).what, "ms": round((time.perf_counter() - t) * 1000)})

    await asyncio.gather(*(one(*c) for _ in range(args.reps) for c in cases))
    await getattr(backend, "aclose", lambda: asyncio.sleep(0))()
    return rows


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--out", default="")
    args = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    rows = asyncio.run(main_async(args))
    for group in ("unclear", "ordinary", "not asked"):
        some = [r for r in rows if r["group"] == group]
        right = [r for r in some if r["yes"] is not None and (r["yes"] >= 0.55 if r["asked"] else r["yes"] <= 0.35)]
        wrong = [r for r in some if r["yes"] is not None and (r["yes"] <= 0.35 if r["asked"] else r["yes"] >= 0.55)]
        print(f"{group}: {len(right)}/{len(some)} right, {len(wrong)} wrong, {len(some) - len(right) - len(wrong)} undecided")
        for r in some:
            if r not in right:
                print(f"   yes={r['yes']} want={r['asked']}  {r['said'][:80]!r} -> {r['job'][:70]!r}")
    ms = sorted(r["ms"] for r in rows)
    print(f"median {ms[len(ms) // 2]} ms, 95% under {ms[int(len(ms) * .95)]} ms, worst {ms[-1]} ms, {len(rows)} calls")
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
