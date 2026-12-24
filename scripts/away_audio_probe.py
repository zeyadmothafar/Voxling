"""Probe: are words that go out in one burst, as after a dropped connection, heard like words said in real time?

    python scripts/away_audio_probe.py            # two short conversations with the real service, about 1 cent

While the voice connection is away, Voxling keeps what the microphone hears (the newest 10 s) and sends it when the
connection is back (``GeminiLiveBackend._send_away``). That audio then arrives much faster than it was spoken. This
probe says one sentence with Windows' own voice to a real ``gemini-4-live`` session twice: once in real time, once kept
as during a drop and sent in one burst, and prints what the service wrote down for each and how long the answer took.

Nothing of the user's is used: the microphone is not opened, the sentence is the script's own, and spending goes to a
throwaway ledger. The key is read as the app reads it and never printed.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import next_step_probe as nsp  # noqa: E402  (sets VOXLING_HOME to a temporary folder, sys.path for src)

from voxling.brain.live.gemini import make_live_backend  # noqa: E402
from voxling.core.config import Settings  # noqa: E402

SENTENCE = "What is the capital of Australia?"
WORDS = ("capital", "australia")
SILENCE = bytes(nsp.CHUNK)
CHUNK_S = nsp.CHUNK / 32000.0


async def run(burst: bool, lead_s: float) -> dict:
    s = Settings()
    s.live_web_search = False
    be = make_live_backend(s, nsp.read_secrets())
    speech = bytes(int(lead_s / CHUNK_S) * nsp.CHUNK) + nsp.speech_pcm(SENTENCE)
    chunks = [speech[i:i + nsp.CHUNK] for i in range(0, len(speech), nsp.CHUNK)]
    heard: list[str] = []
    said: list[str] = []
    marks: dict[str, float] = {}
    over = asyncio.Event()
    ready = asyncio.Event()

    async def pull() -> None:
        async for ev in be.events():
            if ev.kind == "ready":
                ready.set()
            elif ev.kind == "transcript_in" and ev.text:
                heard.append(ev.text)
                marks.setdefault("heard", time.monotonic())
            elif ev.kind == "audio":
                marks.setdefault("audio", time.monotonic())
            elif ev.kind == "transcript_out" and ev.text:
                said.append(ev.text)
            elif ev.kind == "turn_complete" and said:
                over.set()
            elif ev.kind in ("closed", "error"):
                over.set()
                return

    await be.connect("You are a helpful assistant. Answer in one short sentence, in English.", [])
    reader = asyncio.ensure_future(pull())
    try:
        await asyncio.wait_for(ready.wait(), 15)
        for _ in range(12):  # half a second of a quiet room first
            await be.send_audio(SILENCE)
            await asyncio.sleep(CHUNK_S)
        if burst:
            be._state = "reconnecting"  # as while the connection is away: the audio is kept, not sent
            for chunk in chunks:
                await be.send_audio(chunk)
            kept = be._away_bytes / 32000.0
            be._send_away()  # as when it is back (``_reconnect``)
            be._state = "open"
            be._kick()
        else:
            kept = 0.0
            for chunk in chunks:
                await be.send_audio(chunk)
                await asyncio.sleep(CHUNK_S)
        sent = time.monotonic()
        while not over.is_set() and time.monotonic() - sent < 12:
            await be.send_audio(SILENCE)  # the room after the words, in real time
            await asyncio.sleep(CHUNK_S)
    finally:
        await be.close()
        reader.cancel()
    words = " ".join(heard).lower()
    return {"burst": burst, "kept_s": round(kept, 1), "spoken_s": round(len(speech) / 32000.0, 1),
            "heard": " ".join(" ".join(heard).split()), "all_words": all(w in words for w in WORDS),
            "heard_after_s": round(marks["heard"] - sent, 2) if "heard" in marks else None,
            "answer_after_s": round(marks["audio"] - sent, 2) if "audio" in marks else None,
            "answer": " ".join(" ".join(said).split())[:160]}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--lead", type=float, default=2.0, help="seconds of quiet kept before the words (a drop is mostly quiet)")
    p.add_argument("--only", choices=["burst", "live"], default=None)
    args = p.parse_args(argv)
    ok = True
    for burst in ([False, True] if args.only is None else [args.only == "burst"]):
        r = asyncio.run(run(burst, args.lead))
        ok = ok and r["all_words"]
        print(("kept and sent in one burst" if burst else "said in real time") + f": {r}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
