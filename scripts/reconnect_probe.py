"""Probe: what the real service does when a session is asked for again while Google still holds its connection.

    python scripts/reconnect_probe.py             # one short conversation with the real service, a few cents
    python scripts/reconnect_probe.py --idle 60,85  # free: does the worker's connection stay open that long?

On 24 Dec 2026 a voice connection dropped in a way Google did not notice, and every resume was refused ("already
connected to an existing client") about 2.5 s after it was asked. A drop like that cannot be made on purpose, but what
Google saw then can: this probe keeps the first connection open and asks for the same session a second time. It times

- the resume (refused? after how long?),
- a fresh session opened beside it (how long until it is set up?), and
- ``GeminiLiveBackend._resume_or_fresh``, the code that picks between the two after a drop.

With ``--burst fresh`` (or ``resumed``) it then drops its own connection and holds the reconnect back for ten seconds
while a sentence is said. The backend keeps that audio and sends it in one piece when the connection is back
(``_send_away``), after the notes a fresh session starts with. The probe prints when the service reported speech, when
it wrote the words down, and when it answered.

``--idle`` is about the job worker's connection instead (``job_worker.KEEPALIVE_S``): a free read of the model's own
entry, a wait, the same read again, and whether a new connection had to be made for it.

Nothing of the user's is used: the microphone is not opened, the sentence is the script's own, and spending goes to a
throwaway ledger. The key is read as the app reads it and never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import next_step_probe as nsp  # noqa: E402  (sets VOXLING_HOME to a temporary folder, sys.path for src)

from voxling.brain.live import job_worker  # noqa: E402
from voxling.brain.live.gemini import make_live_backend  # noqa: E402
from voxling.core.config import Settings  # noqa: E402

SENTENCE = "What is the capital of Australia?"
SECOND = "And what is the capital of Canada?"
SILENCE = bytes(nsp.CHUNK)
CHUNK_S = nsp.CHUNK / 32000.0


async def _timed(coro: Any) -> tuple[float, Any]:
    began = time.monotonic()
    try:
        result = await coro
    except Exception as exc:  # noqa: BLE001 - the probe reports it
        result = exc
    return time.monotonic() - began, result


async def _say(be: Any, text: str, over: asyncio.Event) -> None:
    speech = nsp.speech_pcm(text)
    for i in range(0, len(speech), nsp.CHUNK):
        await be.send_audio(speech[i:i + nsp.CHUNK])
        await asyncio.sleep(CHUNK_S)
    sent = time.monotonic()
    while not over.is_set() and time.monotonic() - sent < 12:
        await be.send_audio(SILENCE)
        await asyncio.sleep(CHUNK_S)


async def held(burst: str) -> dict:
    s = Settings()
    s.live_web_search = False
    be = make_live_backend(s, nsp.read_secrets())
    out: dict[str, Any] = {}
    events: list[tuple[float, str, str]] = []
    over = asyncio.Event()
    ready = asyncio.Event()

    async def pull() -> None:
        async for ev in be.events():
            now = time.monotonic()
            if ev.kind == "ready":
                ready.set()
            elif ev.kind == "activity":
                events.append((now, "speech starts" if ev.active else "speech ends", ""))
            elif ev.kind == "transcript_in" and ev.text.strip():
                events.append((now, "words", ev.text.strip()))
            elif ev.kind == "audio" and ev.audio:
                events.append((now, "answer", ""))
            elif ev.kind == "turn_complete":
                over.set()
            elif ev.kind in ("closed", "error"):
                over.set()
                return

    await be.connect("You are a helpful assistant. Answer in one short sentence, in English.", [])
    reader = asyncio.ensure_future(pull())
    extra: list[Any] = []
    try:
        await asyncio.wait_for(ready.wait(), 15)
        await _say(be, SENTENCE, over)  # one turn, so that Google gives a handle to resume with
        for _ in range(40):
            if be._handle:
                break
            await be.send_audio(SILENCE)
            await asyncio.sleep(0.1)
        out["handle"] = bool(be._handle)
        if not be._handle:
            return out
        # Google still holds this session: the first connection stays open while it is asked for again.
        resume_s, resumed = await _timed(be._open(resume=True, timeout=20.0))
        out["resume"] = (f"refused ({getattr(resumed, 'kind', type(resumed).__name__)})" if isinstance(resumed, Exception)
                         else "accepted")
        out["resume_s"] = round(resume_s, 2)
        if not isinstance(resumed, Exception):
            extra.append(resumed)
        fresh_s, fresh = await _timed(be._open(resume=False, timeout=20.0))
        out["fresh"] = "failed: " + type(fresh).__name__ if isinstance(fresh, Exception) else "set up"
        out["fresh_s"] = round(fresh_s, 2)
        if not isinstance(fresh, Exception):
            extra.append(fresh)
        both_s, both = await _timed(be._resume_or_fresh(20.0))
        if isinstance(both, Exception):
            out["resume_or_fresh"] = "failed: " + type(both).__name__
        else:
            ws, was_fresh = both
            out["resume_or_fresh"] = "fresh session" if was_fresh else "resumed"
            extra.append(ws)
        out["resume_or_fresh_s"] = round(both_s, 2)
        if burst:
            # A drop as the backend itself sees one, held for ten seconds: its own reconnect runs (``_reconnect``), the
            # microphone's audio is kept meanwhile and goes out in one piece when the connection is back, after the
            # notes that waited. ``fresh``: as on 24 Dec, the conversation goes on in a fresh session with a summary.
            for ws in extra:
                await be._drop(ws)
            extra.clear()
            real_open = be._open

            async def late_open(**kw: Any) -> Any:
                be._open = real_open
                await asyncio.sleep(10.0)
                return await real_open(**kw)

            be._open = late_open
            be._start_fresh = burst == "fresh"
            over.clear()
            events.clear()
            ready.clear()
            speech = bytes(int(5.0 / CHUNK_S) * nsp.CHUNK) + nsp.speech_pcm(SECOND)
            be._ws.transport.abort()  # the line drops
            for _ in range(100):
                if be._state == "reconnecting":
                    break
                await asyncio.sleep(0.02)
            out["dropped"] = be._state == "reconnecting"
            for i in range(0, len(speech), nsp.CHUNK):  # said while it is away, in real time
                await be.send_audio(speech[i:i + nsp.CHUNK])
                await asyncio.sleep(CHUNK_S)
            while not ready.is_set() and be._state == "reconnecting":
                await be.send_audio(SILENCE)
                await asyncio.sleep(CHUNK_S)
            sent = time.monotonic()
            out["kept_s"] = round(be.kept_s, 1)
            out["back_as"] = "fresh session" if be.fresh_sessions else "resumed"
            while not over.is_set() and time.monotonic() - sent < 15:
                await be.send_audio(SILENCE)
                await asyncio.sleep(CHUNK_S)
            out["after_the_burst"] = [(round(at - sent, 2), what, text[:60]) for at, what, text in events
                                      if what != "answer"][:12]
            first = next((at for at, what, _t in events if what == "answer"), None)
            out["answer_after_s"] = None if first is None else round(first - sent, 2)
    finally:
        for ws in extra:
            try:
                await be._drop(ws)
            except Exception:  # noqa: BLE001
                pass
        await be.close()
        reader.cancel()
    return out


async def idle(waits: list[float]) -> list[dict]:
    """Does a connection the worker leaves idle stay open? A free read, a wait, the same read: was a new connection made?"""
    import httpx

    key = (nsp.read_secrets().get("gemini") or "").strip()
    model = job_worker.GeminiWorkerModel(key, "gemini-4-hydrogen")
    client = model._http()
    url = job_worker.MODEL_URL.format(model=model.model)
    rows: list[dict] = []
    try:
        for wait in waits:
            seen: list[str] = []

            async def trace(name: str, info: dict) -> None:
                if name.endswith(".started") and ("connect_tcp" in name or "start_tls" in name):
                    seen.append(name)

            await client.get(url, headers={"x-goog-api-key": key})
            await asyncio.sleep(wait)
            began = time.monotonic()
            try:
                r = await client.get(url, headers={"x-goog-api-key": key}, extensions={"trace": trace})
                status: Any = r.status_code
            except httpx.HTTPError as exc:
                status = type(exc).__name__
            rows.append({"idle_s": wait, "new_connection": bool(seen), "second_read_s": round(time.monotonic() - began, 3),
                         "status": status})
            print(rows[-1], flush=True)
    finally:
        await model.aclose()
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--burst", choices=["fresh", "resumed"], default="",
                   help="then drop the connection for ten seconds while a sentence is said, and come back that way")
    p.add_argument("--idle", default="", help="seconds to leave the worker's connection idle, e.g. 60,85 (free)")
    args = p.parse_args(argv)
    if args.idle:
        asyncio.run(idle([float(x) for x in args.idle.split(",") if x.strip()]))
        return 0
    out = asyncio.run(held(args.burst))
    for k, v in out.items():
        print(f"{k}: {v}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
