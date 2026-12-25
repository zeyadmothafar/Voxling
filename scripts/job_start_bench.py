"""Bench: how long the job worker's first reply takes, and what that time is made of.

    python scripts/job_start_bench.py --variants base,stream --reps 2
    python scripts/job_start_bench.py --variants stream,few_tools --only event,read_six --out start.json

A job starts with one ``generateContent`` call of the worker's model (``brain/live/job_worker.py``): the instruction,
every skill as a function (about 31,000 tokens) and the request. The user waits for it before anything happens. This
sends that same call, built the way the app builds it (the real instruction, the real tool list, the bench's stand-in
skills), with the user's Gemini key read as the app reads it (never printed), and times it. No live conversation is
opened and no skill runs: the first reply is all that is looked at.

Variants:
  base       one answer, read whole (how a job started until 24 Dec 2026)
  stream     the same call as a stream: when the first step's call is complete, and when the reply ends
  few_tools  stream, with only the tools the reply needs: what a much shorter request would save at the most
  no_rules   stream, with the worker's own rules and no voice instruction: what a shorter instruction saves at the most
  cold       stream, with one word added in front of the instruction, so nothing of it is cached

Each line: the request, the variant, seconds to the headers, to the first step's call, to the end of the reply, the
calls it made, input tokens (cached), and the cost by the price table.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import job_brain_bench as jbb  # noqa: E402  (sets VOXLING_HOME to a temporary folder, sys.path for src/tests)
import next_step_probe as nsp  # noqa: E402

import httpx  # noqa: E402

from voxling.brain.live import job_worker  # noqa: E402
from voxling.core.config import Settings  # noqa: E402

REQUESTS = {
    # one skill does it
    "event": "Create an event in my Google calendar for tomorrow at 7 pm called dinner party.",
    "notepad": "Open Notepad.",
    # several calls in the first reply
    "read_six": "Read the six Word documents Report 1 to Report 6 on my Desktop and tell me in a sentence what each "
                "one is about.",
    # several steps, one after another
    "pdf_zip": "How many PDF files are in my Downloads folder? Put them all in one zip file on my Desktop.",
}
NOTE = jbb.BROWSER_NOTE
STREAM_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"


async def worker_parts() -> tuple[str, list, Any]:
    """The worker's instruction and tools, as a conversation of the app builds them (on a scripted live backend)."""
    from tests.test_brain_loop import FakeElements, FakeInput, FakeMonitor, FakeShell
    from tests.test_live_session import FakeBrain, LiveEventsRecorder
    from voxling.brain.live.fake import FakeLiveBackend
    from voxling.brain.live.session import LiveDeps, LiveSession
    from voxling.core.safety import SafetyGate

    s = Settings()
    s.history_enabled = False
    s.mode = "background"
    s.live_echo_cancel = False
    world = jbb.World()
    skills = jbb.stand_ins(world)
    secrets = nsp.read_secrets()
    common = dict(settings=s, capture=nsp.probe_capture(), shell=FakeShell(), elements=FakeElements(),
                  input_backend=FakeInput(), monitor=FakeMonitor(), gate=SafetyGate(confirmations=s.confirmations),
                  events=LiveEventsRecorder(), make_provider=lambda spec: None, fast_spec=lambda spec: spec,
                  decider=lambda: None, secrets=secrets)
    session = LiveSession(LiveDeps(**common, backend=FakeLiveBackend(), mic=nsp.SilentMic(), speaker=nsp.TimedSpeaker(),
                                   brain=FakeBrain(), skills=skills, echo=None, detector=None))
    await session.start()
    try:
        system = job_worker.PREAMBLE + job_worker.BRAIN_RULES + str(session.instruction or "")
        worker = job_worker.JobWorker(None, system=str(session.instruction or ""), tools=session.tool_list,
                                      step=None, skills=session.tools.skills.registry, brain=True)
        return system, list(worker.tools), secrets
    finally:
        await session.stop()


def _usage(meta: Any) -> tuple[int, int, int]:
    u = job_worker.usage_of(meta)
    return u.input_tokens, u.cached_tokens, u.output_tokens


def _cost(model: str, meta: Any) -> float:
    from voxling.brain.prices import text_cost

    return text_cost(model, job_worker.usage_of(meta))


async def one(client: httpx.AsyncClient, key: str, model: Any, system: str, tools: list, request: str, *,
              stream: bool) -> dict[str, Any]:
    first = f"{NOTE}\n\nThe request: {request}"
    body = model.body(system, tools, [{"role": "user", "parts": [{"text": first}]}])
    began = time.perf_counter()
    out: dict[str, Any] = {"calls": [], "first_call_s": None}
    meta: Any = None
    if not stream:
        r = await client.post(job_worker.URL.format(model=model.model), headers={"x-goog-api-key": key}, json=body)
        out["headers_s"] = out["end_s"] = round(time.perf_counter() - began, 2)
        if r.status_code != 200:
            return {**out, "error": r.status_code}
        data = r.json()
        parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        out["calls"] = [p["functionCall"]["name"] for p in parts if isinstance(p.get("functionCall"), dict)]
        out["first_call_s"] = out["end_s"] if out["calls"] else None
        meta = data.get("usageMetadata")
    else:
        async with client.stream("POST", STREAM_URL.format(model=model.model), headers={"x-goog-api-key": key},
                                 json=body) as r:
            out["headers_s"] = round(time.perf_counter() - began, 2)
            if r.status_code != 200:
                await r.aread()
                return {**out, "error": r.status_code}
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                try:
                    data = json.loads(line[5:].strip())
                except ValueError:
                    continue
                parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                for p in parts:
                    if isinstance(p.get("functionCall"), dict):
                        if not out["calls"]:
                            out["first_call_s"] = round(time.perf_counter() - began, 2)
                        out["calls"].append(p["functionCall"]["name"])
                meta = data.get("usageMetadata") or meta
            out["end_s"] = round(time.perf_counter() - began, 2)
    tokens_in, cached, tokens_out = _usage(meta)
    return {**out, "in": tokens_in, "cached": cached, "out": tokens_out, "usd": round(_cost(model.model, meta), 5)}


async def main_async(args: argparse.Namespace) -> list[dict[str, Any]]:
    system, tools, secrets = await worker_parts()
    key = (secrets.get("gemini") or "").strip()
    if not key:
        print("no Gemini key is saved")
        return []
    model = job_worker.GeminiWorkerModel(key, args.model, thinking=args.thinking)
    wanted = [k for k in REQUESTS if not args.only or k in args.only.split(",")]
    rows: list[dict[str, Any]] = []
    spent = 0.0
    print(f"model {args.model}, thinking {args.thinking}; instruction {len(system)} chars, {len(tools)} tools")
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        for variant in args.variants.split(","):
            for rep in range(args.reps):
                for name in wanted:
                    if spent >= args.max_usd:
                        print(f"stopping: ${spent:.2f} spent")
                        return rows
                    sys_text, tool_list = system, tools
                    if variant == "few_tools":
                        keep = {"office.calendar_event", "apps.open", "office.word_read", "files.count", "files.zip",
                                "files.find", job_worker.FINISH, job_worker.SCREEN}
                        tool_list = [t for t in tools if t.name in keep]
                    elif variant == "no_rules":
                        sys_text = job_worker.PREAMBLE + job_worker.BRAIN_RULES
                    elif variant == "cold":
                        sys_text = f"({time.time_ns()}) " + system
                    row = await one(client, key, model, sys_text, tool_list, REQUESTS[name], stream=variant != "base")
                    row.update(request=name, variant=variant, rep=rep)
                    spent += float(row.get("usd") or 0.0)
                    rows.append(row)
                    print(f"{name:9} {variant:9} headers={row.get('headers_s')} first_call={row.get('first_call_s')} "
                          f"end={row.get('end_s')} calls={','.join(row.get('calls') or []) or '-'} "
                          f"in={row.get('in')} cached={row.get('cached')} out={row.get('out')} usd={row.get('usd')} "
                          f"{'ERROR ' + str(row['error']) if row.get('error') else ''}", flush=True)
    print(f"spent ${spent:.3f}")
    for variant in args.variants.split(","):
        mine = [r for r in rows if r["variant"] == variant and r.get("first_call_s") is not None]
        if mine:
            print(f"{variant:9} n={len(mine)} first call median {statistics.median(r['first_call_s'] for r in mine):.2f} s, "
                  f"end median {statistics.median(r['end_s'] for r in mine):.2f} s")
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--variants", default="base,stream")
    p.add_argument("--only", default="")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--model", default="gemini-4-hydrogen")
    p.add_argument("--thinking", default="low")
    p.add_argument("--max-usd", type=float, default=0.4)
    p.add_argument("--out", default="")
    args = p.parse_args(argv)
    rows = asyncio.run(main_async(args))
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
