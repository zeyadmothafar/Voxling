"""How often the screen check is right about "is it done?", how fast, and what it costs.

    python -m voxling.bench.done_check --order vision,decision --repeat 2 --out done.json

Runs every labelled case of ``voxling.bench.done_cases`` (synthetic windows drawn off screen) through
``voxling.brain.live.judge.judge`` exactly as ``check`` calls it for a "done" check (``strict``), in each
order: ``vision`` (before 2026-12-20: the vision chat model first) and ``decision`` (the decision model
first, the vision model as the second opinion). Reports false yes (said done when it is not), false no,
unsure, time and cost. Cost comes from the spending ledger, which for the run is a throwaway folder.

Costs real money on the user's saved Gemini key: about a cent per case in the vision order, a fraction of
that in the decision order. Never prints the key; never looks at the real screen.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _settings():
    from ..core.config import Settings

    s = Settings()
    s.provider = s.provider if (s.provider or "").startswith("gemini") else "gemini:gemini-3.5-flash"
    s.decider = "google"
    return s


async def _run(order: str, cases, settings, secrets, repeat: int, yes_at: float | None) -> list[dict]:
    from ..brain.decide import decision_backend
    from ..brain.live import judge as J
    from ..brain.live.tools import CHECK_EFFORT, CHECK_MODEL_GEMINI, LiveTools
    from ..brain.live.prompt import done_question
    from ..brain.providers import make_provider
    from ..core import spending

    if yes_at is not None:
        J.DONE_YES_AT = yes_at
    rows: list[dict] = []
    for rep in range(repeat):
        for case in cases:
            charges: list = []
            book = spending.ledger()
            book.listen(charges.append)

            async def ask_vision(messages):
                p = make_provider(CHECK_MODEL_GEMINI, settings, secrets)
                try:
                    return await asyncio.wait_for(LiveTools._collect(p, messages, CHECK_EFFORT), 15)
                finally:
                    await p.aclose()

            ev = J.Evidence(question=done_question(case.request, case.title), now=case.now, before=case.before,
                            state=case.state, editor=case.editor, about=f'In front: window "{case.title}".')
            t = time.perf_counter()
            try:
                v = await J.judge(ev, decider=lambda: decision_backend(settings, secrets), ask_vision=ask_vision,
                                  strict=True, order=order)
                answer, path, p_yes, p_text, vision = v.answer, v.path, v.p_yes, v.p_text, v.vision
            except Exception as exc:  # noqa: BLE001 - counted, the run goes on
                answer, path, p_yes, p_text, vision = "error", f"{type(exc).__name__}", None, None, ""
            secs = time.perf_counter() - t
            await asyncio.sleep(0.05)
            book.unlisten(charges.append)
            cost = sum(c.usd for c in charges)
            rows.append({"order": order, "run": rep + 1, "case": case.id, "kind": case.kind, "label": case.label,
                         "answer": answer, "path": path, "p_yes": p_yes, "p_text": p_text, "vision": vision,
                         "seconds": round(secs, 2), "cost": cost,
                         "models": sorted({c.model for c in charges})})
            print(f"{order:8} {case.id:16} label={case.label:3} got={answer:6} via={path:16} "
                  f"p={'-' if p_yes is None else f'{p_yes:.3f}'} {secs:5.2f}s ${cost:.5f}", flush=True)
    return rows


async def _run_worker(cases, settings, secrets, repeat: int) -> list[dict]:
    """The screen worker's own last check (``screen_worker.decided_done``), the decision model's part of it alone: what it
    is not sure of goes to the slower model, so all that can go wrong with it is a sure yes that is not true."""
    from types import SimpleNamespace

    from PIL import Image

    from ..brain.decide import decision_backend
    from ..brain.live.judge import DONE_YES_AT
    from ..brain.screen_worker import decided_done

    def shot(jpeg: bytes) -> SimpleNamespace:
        import io

        return SimpleNamespace(image=Image.open(io.BytesIO(jpeg)).convert("RGB"))

    gate = asyncio.Semaphore(6)

    async def one(case, rep: int) -> dict:
        async with gate:
            t = time.perf_counter()
            p = await decided_done(lambda: decision_backend(settings, secrets), case.request, shot(case.before or case.now),
                                   shot(case.now), case.state)
        answer = "yes" if p is not None and p >= DONE_YES_AT else "asks"
        return {"order": "worker", "run": rep + 1, "case": case.id, "kind": case.kind, "label": case.label,
                "answer": answer, "p_yes": p, "seconds": round(time.perf_counter() - t, 2), "cost": 0.0}

    rows = list(await asyncio.gather(*(one(c, r) for r in range(repeat) for c in cases)))
    for r in rows:
        print(f"worker   {r['case']:22} label={r['label']:3} got={r['answer']:5} p={r['p_yes']} {r['seconds']:5.2f}s")
    return rows


def _pressed() -> list:
    """The windows of ``press_cases`` as cases for this check: nearly all of them are unfinished, many by one press."""
    from ..brain.screen_worker import _jpeg, _state_line
    from .done_cases import Case
    from .press_cases import DONE, build

    out = []
    for c in build():
        label = "yes" if c.done else "no" if DONE not in c.right else "-"
        state = "\n".join(_state_line(e) for e in c.shot.table.elements[:60])
        out.append(Case(c.id, "press", c.job, label, _jpeg(c.shot), _jpeg(c.first), state, title=c.shot.window.title))
    return out


def summary(rows: list[dict]) -> str:
    lines = [f"{'order':9} {'n':>3} {'right':>6} {'falseYes':>8} {'falseNo':>7} {'unsure':>6} {'medianS':>7} "
             f"{'p90S':>5} {'$/check':>8}"]
    for order in dict.fromkeys(r["order"] for r in rows):
        rs = [r for r in rows if r["order"] == order]
        right = sum(r["answer"] == r["label"] for r in rs)
        fy = sum(r["answer"] == "yes" and r["label"] == "no" for r in rs)
        fn = sum(r["answer"] == "no" and r["label"] == "yes" for r in rs)
        un = sum(r["answer"] not in ("yes", "no") for r in rs)
        secs = sorted(r["seconds"] for r in rs)
        p90 = secs[min(len(secs) - 1, int(len(secs) * 0.9))]
        lines.append(f"{order:9} {len(rs):3} {right:6} {fy:8} {fn:7} {un:6} {statistics.median(secs):7.2f} "
                     f"{p90:5.2f} {sum(r['cost'] for r in rs) / len(rs):8.5f}")
    return "\n".join(lines)


def by_view(rows: list[dict]) -> str:
    """How finished work, and work with something missing, is judged in each view of the ordinary set."""
    lines = [f"{'view':16} {'finished: yes/no/unsure':>24} {'missing: yes/no/unsure':>24}"]
    for view in dict.fromkeys(r["kind"] for r in rows):
        cells = []
        for label in ("yes", "no"):
            got = [r["answer"] for r in rows if r["kind"] == view and r["label"] == label]
            cells.append("/".join(str(sum(a == w for a in got)) for w in ("yes", "no")) + f"/{sum(a not in ('yes', 'no') for a in got)}")
        lines.append(f"{view:16} {cells[0]:>24} {cells[1]:>24}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m voxling.bench.done_check")
    ap.add_argument("--order", default="vision,decision", help="vision, decision, worker (a screen job's last check)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--cases", default="all", help="comma-separated case ids")
    ap.add_argument("--set", default="built", choices=("built", "ordinary", "press"),
                    help="ordinary: finished and unfinished work in small, scrolled, blurry and unreadable windows; "
                         "press: every window of press_cases, most of them a step or two before the end")
    ap.add_argument("--yes-at", type=float, default=None, help="override judge.DONE_YES_AT (calibration)")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "voxling-bench" / "done-check.json"))
    args = ap.parse_args(argv)
    home = tempfile.mkdtemp(prefix="voxling-done-check-")
    os.environ["VOXLING_HOME"] = home  # the run's spending ledger and settings stay out of the user's own
    from ..core import spending
    from ..win.credentials import CredentialStore
    from .done_cases import build, ordinary

    spending.use_ledger(spending.Ledger(folder=Path(home) / "spending"))
    cases = ordinary() if args.set == "ordinary" else _pressed() if args.set == "press" else build()
    if args.cases != "all":
        want = set(args.cases.split(","))
        cases = [c for c in cases if c.id in want]
    settings, secrets = _settings(), CredentialStore()
    rows: list[dict] = []
    for order in args.order.split(","):
        if order == "worker":
            rows += asyncio.run(_run_worker(cases, settings, secrets, args.repeat))
            continue
        rows += asyncio.run(_run(order, cases, settings, secrets, args.repeat, args.yes_at))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(summary(rows))
    if args.set == "ordinary":
        print(by_view(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
