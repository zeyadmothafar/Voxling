"""Probe: a sneeze, a cough or "stop" in the middle of an answer, through a real ``gemini-4-live`` conversation.

    python scripts/sneeze_probe.py DIR other_achoo_Puck other_achoo_Leda word_stop_Puck     # sounds of speech_judge_bench.py
    python scripts/sneeze_probe.py DIR --at 6 --ask "..." --save OUT other_achoo_Puck       # keep what was heard as WAV
    python scripts/sneeze_probe.py DIR --step 9 --at 2 other_achoo_Puck                     # during a step that takes 9 s
    VOXLING_BENCH_SRC=<another checkout>/src python scripts/sneeze_probe.py ...             # another copy, for "before"

DIR holds the clips ``speech_judge_bench.py make DIR --gemini`` made. The session, the judge, the echo guard and the
speaker's queue are the real ones; the microphone and the sound card are stand-ins, so nothing is heard and nothing is
listened to. It is a headset's situation (no echo in the room): the sound over Voxling's voice reaches the judge as it
is. The Gemini key is read as the app reads it and never printed; spending goes to a throwaway ledger, and each run
costs about one to three cents.

Printed for each run: how long after the sound's start the voice was silent, what the service wrote down for it, what
was heard and shown after it, and what else was asked of the model.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import next_step_probe as nsp  # noqa: E402  (sets VOXLING_HOME to a temporary folder, sys.path for src/tests)

import numpy as np  # noqa: E402

from voxling.brain.live import session as live_session  # noqa: E402
from voxling.core import spending  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.core.safety import SafetyGate  # noqa: E402

ASK = "Explain to me how a mortgage works, in about ten sentences."
ASK_STEP = "Make the sales chart for June, please, and tell me when it's there."


class Card:
    """The sound card: takes 20 ms from the speaker's queue every 20 ms, and keeps them."""

    def __init__(self, speaker: Any, sd: Any) -> None:
        self.speaker, self.sd, self.out, self.when = speaker, sd, [], []

    async def run(self) -> None:
        nxt = time.monotonic()
        while True:
            if self.sd.streams:
                x = self.sd.streams[-1].pull()
                self.out.append(np.asarray(x).copy())
                self.when.append(time.monotonic())
            nxt += 0.02
            await asyncio.sleep(max(0.0, nxt - time.monotonic()))

    def silent_after(self, t: float) -> float | None:
        """Seconds from ``t`` to the first of 160 ms without a sound."""
        loud = [np.abs(x).max() > 40 for x in self.out]
        for i, when in enumerate(self.when[:-8]):
            if when >= t and not any(loud[i: i + 8]):
                return round(when - t, 2)
        return None


async def run_one(folder: Path, name: str, args: argparse.Namespace, secrets: Any) -> dict[str, Any]:
    import speech_judge_bench as bench

    from tests.test_brain_loop import FakeCapture, FakeElements, FakeInput, FakeMonitor, FakeShell
    from tests.test_live_session import FakeBrain, LiveEventsRecorder
    from tests.test_voice_stream import FakeSD
    from voxling.brain.live.gemini import make_live_backend
    from voxling.skills.base import FunctionSkill, SkillResult
    from voxling.voice.echo import make_detector
    from voxling.voice.judge import make_judge
    from voxling.voice.stream import EchoGuard, SpeakerStream

    s = Settings()
    s.history_enabled, s.live_web_search, s.mode, s.ui_language = False, False, "background", "en"
    s.live_silence_end_s = 600
    backend, sd = make_live_backend(s, secrets), FakeSD()
    speaker, mic, ev = SpeakerStream(sd=sd), nsp.SilentMic(), LiveEventsRecorder()
    shown: list[tuple[int, str]] = []
    ev.voice_caption = lambda line, text, spoken, final: shown.append((line, text[:spoken]))
    guard = EchoGuard("headphones")
    guard.judge = make_judge()
    sent, send = [], backend.send_text

    async def send_text(text: str) -> None:
        sent.append(text)
        await send(text)

    backend.send_text = send_text
    steps: list[tuple[str, float]] = []

    async def slow(_args: Any, _ctx: Any) -> Any:
        steps.append(("began", time.monotonic()))
        try:
            await asyncio.sleep(args.step)
        except asyncio.CancelledError:
            steps.append(("CANCELLED", time.monotonic()))
            raise
        steps.append(("done", time.monotonic()))
        return SkillResult(True, "The chart of the June sales is in Sales.xlsx, on the sheet Chart.")

    chart = FunctionSkill("excel.sales_chart", "Make the chart of a month's sales in the sales workbook.",
                          {"type": "object", "properties": {"month": {"type": "string"}}}, slow, read_only=True)
    session = live_session.LiveSession(live_session.LiveDeps(
        settings=s, backend=backend, mic=mic, speaker=speaker, capture=FakeCapture(), shell=FakeShell(),
        elements=FakeElements(), input_backend=FakeInput(), monitor=FakeMonitor(), gate=SafetyGate(confirmations=s.confirmations),
        events=ev, brain=FakeBrain(), make_provider=lambda spec: None, fast_spec=lambda spec: "",
        skills={chart.name: chart} if args.step else {},
        secrets=secrets, echo=guard, detector=make_detector(s)))
    session.tools.summaries = False
    t0, log = time.monotonic(), []
    emit = backend._emit

    def seen(e: Any) -> None:
        if e.kind in ("activity", "interrupted", "turn_complete", "transcript_in", "transcript_out", "tool_call", "tool_cancel"):
            log.append((time.monotonic(), e.kind, e.text or {"activity": str(e.active), "tool_call": f"{e.name} {e.call_id[-4:]}",
                                                             "tool_cancel": " ".join(i[-4:] for i in e.ids)}.get(e.kind, "")))
        emit(e)

    backend._emit = seen
    card = Card(speaker, sd)
    await session.start()
    playing = asyncio.ensure_future(card.run())
    began = None
    try:
        await asyncio.sleep(1.0)
        session.send_text(args.ask or (ASK_STEP if args.step else ASK))
        while time.monotonic() - t0 < 20 and not (began and time.monotonic() - began > args.at):
            await asyncio.sleep(0.02)
            if began is None and (steps if args.step else speaker.playing):
                began = time.monotonic()
        x = bench.read(folder / f"{name}.wav")
        lead = int(np.argmax(np.abs(x) > np.abs(x).max() * 0.04))
        x = x[max(0, lead - 160):]
        for n in range(args.times):
            if n:
                await asyncio.sleep(args.gap + len(x) / 16000)
            at = time.monotonic()
            before = shown[-1][1] if shown else ""
            mic.say((x / np.abs(x).max() * args.loud).astype("<i2").tobytes())
        quiet = None
        while time.monotonic() - at < args.limit:
            await asyncio.sleep(0.05)
            busy = (session._model_turn_open or speaker.pending_ms() > 0 or session._busy > 0
                    or getattr(getattr(session, "overheard", None), "busy", False))
            quiet = None if busy or time.monotonic() - at < 4 else quiet or time.monotonic()
            if quiet and time.monotonic() - quiet > 3:
                break
    finally:
        playing.cancel()
        await asyncio.wait_for(session.stop(), 10)
    if args.save:
        Path(args.save).mkdir(parents=True, exist_ok=True)
        bench.write(Path(args.save) / f"{name}.wav", np.concatenate(card.out).astype("<i2").tobytes(), 24000)
    lines = [t for who, t, final in ev.captions if who == "voxling" and final]
    return {"name": name, "silent_s": card.silent_after(at), "wrote": "".join(t for w, k, t in log if k == "transcript_in" and w > at),
            "before": before[-60:], "lines": lines, "you": [t for who, t, f in ev.captions if who == "you" and f][1:],
            "notes": sent[1:], "finished": bool(quiet), "steps": [(k, round(w - at, 1)) for k, w in steps], "notices": [str(n[1]) for n in ev.notices],
            "bless": [t for _, t in shown if "less you" in t][:1], "usd": session._usage.cost_usd(),
            "said": "".join(t for w, k, t in log if k == "transcript_out" and w > at),
            "log": [(round(w - at, 2), k, t) for w, k, t in log if w > at - 0.5]}


async def main_async(args: argparse.Namespace) -> None:
    secrets = nsp.read_secrets()
    old = spending.use_ledger(spending.Ledger(folder=Path(os.environ["VOXLING_HOME"]) / "ledger-probe"))
    try:
        rows = await asyncio.gather(*(run_one(args.folder, n, args, secrets) for n in args.names), return_exceptions=True)
    finally:
        spending.use_ledger(old)
    for r in rows:
        if isinstance(r, BaseException):
            print(f"FAILED {type(r).__name__}: {str(r)[:160]}")
            continue
        print(f"\n== {r['name']}: silent after {r['silent_s']} s; the service wrote {r['wrote']!r}; "
              f"{'finished' if r['finished'] else 'still going at the end'}; ${r['usd']:.3f}")
        print(f"   shown before it:  ...{r['before']}")
        for line in r["lines"]:
            print(f"   line: {line}")
        if r["steps"]:
            print(f"   the step: {r['steps']}")
        if r["you"] or r["bless"] or r["notices"]:
            print(f"   the user's lines: {r['you']}  'Bless you' shown: {r['bless']}  notices: {r['notices']}")
        for n in r["notes"]:
            print(f"   note: {n[:args.verbose or 150]}")
        if args.verbose:
            print("   " + " | ".join(f"{t} {k} {x}" for t, k, x in r["log"])[: args.verbose * 6])
    print(f"\ntotal ${sum(r['usd'] for r in rows if isinstance(r, dict)):.3f}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder", type=Path)
    p.add_argument("names", nargs="+")
    p.add_argument("--ask", default="")
    p.add_argument("--step", type=float, default=0.0, help="ask for a chart, and the step takes this long; --at counts from it")
    p.add_argument("--at", type=float, default=5.0, help="seconds of the answer before the sound")
    p.add_argument("--times", type=int, default=1, help="the same sound this often")
    p.add_argument("--gap", type=float, default=1.0, help="seconds between two of them")
    p.add_argument("--loud", type=float, default=9000.0, help="the sound's loudest sample")
    p.add_argument("--limit", type=float, default=45.0, help="seconds to listen after the sound")
    p.add_argument("--save", default="")
    p.add_argument("--verbose", type=int, default=0, metavar="CHARS")
    args = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.ERROR)
    if args.verbose:
        logging.getLogger("voxling.live").setLevel(logging.INFO)
        logging.getLogger("voxling.voice.judge").setLevel(logging.INFO)
    asyncio.run(main_async(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
