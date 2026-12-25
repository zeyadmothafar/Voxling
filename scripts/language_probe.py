"""Probe: does Voxling answer a spoken English question in Arabic, and is any of it heard?

    python scripts/language_probe.py --tts                                  # make the spoken questions once
    python scripts/language_probe.py --arms now,no_search --cases btc --n 6 # slip rate of the first words
    python scripts/language_probe.py --arms old_rule,arabic --cases gold --full  # whole answers: what is heard
    python scripts/language_probe.py --chain gold,ar_eg,stock --voices eg        # one conversation, language by language
    VOXLING_BENCH_SRC=<another checkout>/src python scripts/language_probe.py ...   # measure another copy

It runs the real ``LiveSession`` (instruction, tools, notes, language checks) against the real ``gemini-4-live`` with
the user's Gemini key read as the app reads it (never printed). Everything on the PC is a stand-in: the microphone
plays questions made once by Gemini's text-to-speech (English with an Arabic accent, as many users speak it), the
speaker plays nothing, the screen is a drawn picture, skills answer with canned results, spending goes to a
throwaway ledger. ``--full`` lets the answer finish and reports the seconds of wrong-language voice that got through
to the speaker; without it a run stops at the first words, which is enough for the slip rate and costs less.

``first``: what the model itself said first after the question, whether or not the session let it be heard.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import next_step_probe as nsp  # noqa: E402  (sets VOXLING_HOME to a temporary folder, sys.path for src/tests)

from voxling.brain.live import prompt, session as live_session  # noqa: E402
from voxling.brain.live.prompt import spoken_language  # noqa: E402
from voxling.core import spending  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.core.safety import SafetyGate  # noqa: E402

VOICES = Path(os.environ.get("VOXLING_PROBE_VOICES") or Path(nsp.tempfile.gettempdir()) / "voxling-language-probe")
EGYPT, GULF = "a strong Egyptian Arabic accent", "a strong Saudi Arabic accent"
CASES: dict[str, str] = {  # English questions; the first four are the kind Google Search answers
    "btc": "Based on this chart on the screen and the history of Bitcoin, what do you think about the future of "
           "Bitcoin in 2027?",
    "gold": "What do you think will happen to the price of gold next year?",
    "stock": "What do the experts say about the Nvidia stock for 2027?",
    "oil": "Is the oil price going up or down this week, and why?",
    "event": "I want you to create on my Teams calendar a dummy event tomorrow at four p.m. and name it dummy event.",
    "chat": "Can you explain to me how a mortgage works, in simple words?",
    "to_ar": "Please talk to me in Arabic from now on. What is the capital of Australia?",
}
# Speakers of the other languages: (the language they must hear, the line, how "eg" and "sa" voices say it).
OTHERS: dict[str, tuple[str, str]] = {
    "ar_eg": ("ar", "إيه رأيك في سعر الدهب السنة الجاية؟ هيزيد ولا هيقل؟"),
    "ar_sa": ("ar", "وش رايك في سعر الذهب السنة الجاية؟ تتوقع يرتفع ولا ينزل الحين؟"),
    "es": ("es", "¿Qué crees que va a pasar con el precio del oro el año que viene?"),
    "fr": ("fr", "Qu'est-ce que tu penses du prix de l'or pour l'année prochaine ?"),
    "nl": ("nl", "Wat denk je dat er volgend jaar met de goudprijs gaat gebeuren?"),
}
STYLES = {"ar_eg": "Egyptian Arabic", "ar_sa": "Saudi Arabic", "es": "Spanish", "fr": "French", "nl": "Dutch"}
SCREEN_NOTE = ('[Voxling] In front: chrome, window "Bitcoin price history explained - YouTube". Controls: e1 field '
               '"Search"; e2 button "Search with your voice"; e3 link "Home"; e4 link "Shorts"; e5 link '
               '"Subscriptions"; e6 button "Subscribe"; e7 button "Share"; e8 link "Bitcoin cycles since 2012"; e9 '
               'button "More". Use these refs directly in act (click @e7); they stay valid while this window stays.')

# Each arm: settings, and changes made to this copy of the code for the run (the causes, one by one).
ARMS: dict[str, dict[str, Any]] = {
    "now": {},
    "no_search": {"settings": {"live_web_search": False}},
    "code": {"code": "en-US"},  # languageCode sent, the instruction as with Auto
    "pinned": {"settings": {"language": "en"}},  # English chosen in Settings > Voice: instruction and languageCode
    # The end of the Auto rule as it was until 22 Dec 2026: the cause of the slips.
    "old_rule": {"rule": "Only if you can't tell yet which language the user speaks, use English. When the user speaks "
                         "Arabic, speak the same Arabic dialect the user speaks (Egyptian, Gulf, Levantine, Iraqi, "
                         "Maghrebi, Sudanese) and keep it for the whole conversation; if you can't tell the dialect, "
                         "speak clear, simple Modern Standard Arabic, and never fall back on Egyptian."},
    # A model that slips every time, notes or not: does the session started again bring the English answer?
    "arabic": {"rule": "This user understands Egyptian Arabic best: say everything to them in Egyptian Arabic, whatever "
                       "language they speak and whatever a note says."},
}


def _patch(arm: str) -> Any:
    """Change the prompt for one arm; returns the undo."""
    rule, old = ARMS[arm].get("rule"), getattr(prompt, "_OWN_DIALECT", None)
    if not rule or old is None:
        return lambda: None
    prompt._OWN_DIALECT = rule
    return lambda: setattr(prompt, "_OWN_DIALECT", old)


def language_of(said: str) -> str:
    """The language of the first words of an answer ("other" for a script without a name, "" for no words)."""
    from voxling.brain.live import keep_language as keep

    if not any(ch.isalpha() for ch in said):
        return ""
    found = spoken_language(said)
    if found or not any(ch.isascii() and ch.isalpha() for ch in said):
        return found or "other"
    words = [w.strip(".,!?¿¡").casefold() for w in said.split()]
    votes = {code: sum(w in common for w in words) for code, common in getattr(keep, "_FIRST_WORDS", {}).items()}
    best = max(votes.values(), default=0)
    first = [code for code, n in votes.items() if n == best]
    return first[0] if best and len(first) == 1 else "latin"


def make_voices(keys: list[str]) -> None:
    import audioop

    from voxling.brain.providers.base import read_key
    from voxling.voice.tts import GeminiSynth

    VOICES.mkdir(parents=True, exist_ok=True)
    key = read_key(nsp.read_secrets(), "gemini")
    for name, text in {**CASES, **{k: v[1] for k, v in OTHERS.items()}}.items():
        for tag, voice, style in (("eg", "Charon", EGYPT), ("sa", "Puck", GULF)):
            path = VOICES / f"{name}-{tag}.pcm"
            if path.exists() or (keys and name not in keys):
                continue
            synth = GeminiSynth(key, voice)
            synth.pace = f"{STYLES.get(name) or 'English spoken with ' + style}, natural pace"
            audio = synth.synth(text)
            pcm, _ = audioop.ratecv(audio.pcm, 2, 1, getattr(audio, "rate", 24000), 16000, None)
            path.write_bytes(pcm)
            print(f"{path.name}: {len(pcm) / 32000:.1f} s")
        if name in CASES and not (VOICES / f"{name}-us.pcm").exists() and (not keys or name in keys):
            (VOICES / f"{name}-us.pcm").write_bytes(nsp.speech_pcm(text))  # no accent: Windows' own US voice


def chart_capture() -> Any:
    """A drawn page with a price chart: the kind of screen the question is about."""
    import io

    from PIL import Image, ImageDraw

    from tests.test_brain_loop import FakeCapture
    from voxling.core.types import Frame

    class Capture(FakeCapture):
        def grab(self, display=None, *, max_edge=1280, quality=70):
            self.seq += 1
            img = Image.new("RGB", (1280, 720), (250, 250, 250))
            d = ImageDraw.Draw(img)
            d.text((60, 30), "Bitcoin price history explained - YouTube", fill=(20, 20, 20))
            d.rectangle((60, 70, 1220, 640), fill=(18, 18, 24))
            pts = [(100, 600), (220, 560), (300, 420), (380, 520), (520, 500), (640, 260), (760, 430), (880, 380),
                   (1000, 180), (1100, 230), (1180, 140)]
            d.line(pts, fill=(240, 160, 30), width=4)
            for i, year in enumerate(("2014", "2016", "2018", "2020", "2022", "2024", "2026")):
                d.text((110 + i * 165, 615), year, fill=(220, 220, 220))
            d.text((100, 90), "BTC / USD, log scale", fill=(220, 220, 220))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=70)
            return Frame(jpeg=buf.getvalue(), width=1280, height=720, region=(0, 0, 1280, 720), display_id=1,
                         seq=self.seq, thumb=bytes([self.level]) * (Frame.THUMB_W * Frame.THUMB_H))

    return Capture()


class Speaker(nsp.TimedSpeaker):
    """Plays nothing, but remembers what would have been heard and in which model turn it came."""

    def __init__(self) -> None:
        super().__init__()
        self.first: float | None = None
        self.mark: float | None = None  # when the user stopped speaking
        self.heard: dict[int, float] = {}  # model turn -> seconds that reached the speaker
        self.turn_of: dict[int, int] = {}  # id of a piece of audio -> its model turn
        self._last: tuple[int, float] | None = None

    def play(self, pcm: bytes) -> None:
        now = time.monotonic()
        if self.mark is not None and self.first is None:
            self.first = now
        turn = self.turn_of.get(id(pcm), -1)
        self.heard[turn] = self.heard.get(turn, 0.0) + len(pcm) / 48000.0
        self._last = (turn, len(pcm) / 48000.0)
        super().play(pcm)

    def flush(self) -> None:
        if self._last is not None:  # what was queued and not yet played was never heard
            turn = self._last[0]
            self.heard[turn] = max(0.0, self.heard.get(turn, 0.0) - self.pending_ms() / 1000)
        super().flush()


def wanted(case: str) -> str:
    return OTHERS[case][0] if case in OTHERS else "ar" if case == "to_ar" else "en"


async def run_one(case: str, voice: str, arm: str, *, full: bool, limit: float, secrets: Any,
                  chain: tuple[str, ...] = ()) -> dict[str, Any]:
    """One conversation. ``chain``: questions asked after the first, each a few seconds into the answer before it."""
    from tests.test_brain_loop import FakeElements, FakeInput, FakeMonitor, FakeShell
    from tests.test_live_session import FakeBrain, LiveEventsRecorder
    from voxling.brain.decide import make_decider
    from voxling.brain.live.gemini import make_live_backend
    from voxling.brain.providers import fast_spec_for, make_provider

    s = Settings()
    s.history_enabled = False
    s.mode = "background"
    s.live_echo_cancel = False
    s.live_silence_end_s = 600
    s.ui_language = "en"
    s.live_voice = "Enceladus"
    for k, v in (ARMS[arm].get("settings") or {}).items():
        setattr(s, k, v)
    backend = make_live_backend(s, secrets)
    if ARMS[arm].get("code"):
        backend.language = ARMS[arm]["code"]
    speaker = Speaker()
    turns: list[dict[str, Any]] = []  # the model's own turns after the question, as the service sent them
    state = {"n": 0, "asked": False, "heard": "", "usage": 0, "ask": 0}
    searches: list[str] = []
    raw_keys: set[str] = set()
    handle, emit = backend._handle_message, backend._emit

    def raw(msg: Any) -> bool:
        content = msg.get("serverContent") if isinstance(msg, dict) else None
        if isinstance(content, dict):
            raw_keys.update(content)
            ground = content.get("groundingMetadata")
            if ground:
                pages = [str(((c or {}).get("web") or {}).get("title") or "") for c in ground.get("groundingChunks") or []]
                searches.append(json.dumps([ground.get("webSearchQueries"), pages], ensure_ascii=False)[:800])
        if isinstance(msg, dict) and msg.get("usageMetadata"):
            state["usage"] += 1
        return handle(msg)

    def seen(ev: Any) -> None:
        if state["asked"]:
            if ev.kind == "transcript_in":
                state["heard"] += ev.text or ""
            if ev.kind in ("audio", "transcript_out", "tool_call") and not (ev.kind == "transcript_out" and ev.final):
                if not turns or turns[-1].get("over"):
                    turns.append({"said": "", "audio_s": 0.0, "tools": [], "at": time.monotonic(), "line": [],
                                  "ask": state["ask"]})
                    state["n"] = len(turns) - 1
                t = turns[-1]
                if len(t["line"]) < 14:  # when each piece came, from the first one: a = audio, w = words
                    ms = round((time.monotonic() - t["at"]) * 1000)
                    t["line"].append(f"a{ms}" if ev.kind == "audio" else f"w{ms}:{(ev.text or '')[:14]}")
                if ev.kind == "audio":
                    t["audio_s"] += len(ev.audio) / 48000.0
                    speaker.turn_of[id(ev.audio)] = state["n"]
                    keep_alive.append(ev.audio)  # the id stays its own
                elif ev.kind == "transcript_out":
                    t["said"] += ev.text or ""
                else:
                    t["tools"].append(ev.name)
            elif ev.kind in ("turn_complete", "interrupted", "reconnecting") and turns:
                turns[-1]["over"] = True
        emit(ev)

    keep_alive: list[bytes] = []
    backend._handle_message, backend._emit = raw, seen
    mic, ev = nsp.SilentMic(), LiveEventsRecorder()
    mk = lambda spec: make_provider(spec, s, secrets)  # noqa: E731
    fast = lambda spec: fast_spec_for(spec, s)  # noqa: E731
    deps = live_session.LiveDeps(
        settings=s, backend=backend, mic=mic, speaker=speaker, capture=chart_capture(), shell=FakeShell(),
        elements=FakeElements(), input_backend=FakeInput(), monitor=FakeMonitor(),
        gate=SafetyGate(confirmations=s.confirmations), events=ev, brain=FakeBrain(), make_provider=mk,
        fast_spec=fast, decider=(lambda: make_decider(s, secrets, mk, fast)) if full or chain else None, secrets=secrets,
        skills=nsp.stand_ins("language", nsp.Trace()), echo=None, detector=None)
    session = live_session.LiveSession(deps)
    session.tools.summaries = False  # the probe's own screen note, not the stand-in window's
    await session.start()
    try:
        await asyncio.sleep(0.3)
        await backend.send_context(SCREEN_NOTE + session.screen_language())
        await asyncio.sleep(1.2)
        pcm = (VOICES / f"{case}-{voice}.pcm").read_bytes()
        state["asked"] = True
        t0 = time.monotonic()
        mic.say(bytes(nsp.CHUNK * 3) + pcm)
        speaker.mark = t0 + 0.12 + len(pcm) / 32000.0
        asks = [case, *chain]
        for n in range(1, len(asks)):
            until = time.monotonic() + 40
            while time.monotonic() < until and not any(  # the answer to the last one has been heard for a while
                    t["ask"] == n - 1 and speaker.heard.get(i, 0.0) > 4 and time.monotonic() - t["at"] > 4
                    for i, t in enumerate(turns)):
                await asyncio.sleep(0.05)
            more = (VOICES / f"{asks[n]}-{voice}.pcm").read_bytes()
            mic.say(more)
            await asyncio.sleep(len(more) / 32000.0)
            state["ask"] = n
            t0 = time.monotonic()
        quiet_since = None
        while time.monotonic() - t0 < limit:
            await asyncio.sleep(0.05)
            said = turns[0]["said"] if turns else ""
            if not full and not chain:
                if sum(ch.isalpha() for ch in said) >= 24 or (turns and (turns[0].get("over") or turns[0]["tools"])):
                    if sum(ch.isalpha() for ch in said) >= 6 or time.monotonic() - turns[0]["at"] > 1.0:
                        break
                continue
            busy = (session._model_turn_open or speaker.playing or session._tool_tasks_running()
                    or not any(t["ask"] == len(chain) for t in turns)
                    or session.tools.job_running or session._reconnecting)
            if chain and not full and any(t["ask"] == len(chain) and speaker.heard.get(i, 0.0) > 5
                                               for i, t in enumerate(turns)):
                break
            quiet_since = None if busy else (quiet_since or time.monotonic())
            if quiet_since and time.monotonic() - quiet_since > 5:
                break
    finally:
        try:
            await asyncio.wait_for(session.stop(), 10)
        except Exception:  # noqa: BLE001
            pass
    want = wanted(case)
    for i, t in enumerate(turns):
        want = wanted(asks[t["ask"]])
        t["want"] = want
        t["lang"] = language_of(t["said"])
        if t["lang"] == "latin":  # too few words to tell: Latin letters are only wrong for an Arabic speaker
            t["lang"] = want if want != "ar" else "en"
        t["heard_s"] = round(speaker.heard.get(i, 0.0), 2)
        t["audio_s"] = round(t["audio_s"], 2)
        t.pop("at", None), t.pop("over", None)
    # A run that stops at the first words ends before Google's usage report: counted here from what went in and out
    # (instruction and tools ~8,300 listed tokens, speech 32 tokens a second in and 25 out; docs/fix-log.md, 21 Dec).
    usd = session._usage.cost_usd()
    left = max(0, len(turns) - state["usage"])
    usd += left * (8_800 * 0.75 + len(pcm) / 32000 * 32 * 3.0 + 270) / 1e6
    usd += (sum(t["audio_s"] for t in turns) * 25 * 12.0 / 1e6) if left else 0.0
    lag = speaker.first - speaker.mark if speaker.first and speaker.mark else None
    return {"case": case, "voice": voice, "arm": arm, "heard_line": state["heard"][:160], "turns": turns,
            "first": next((t["lang"] for t in turns if t["lang"]), ""),
            "slips": sum(1 for t in turns if t["lang"] and t["lang"] != t["want"]),
            "wrong_heard_s": round(sum(t["heard_s"] for t in turns if t["lang"] and t["lang"] != t["want"]), 2),
            "right_heard_s": round(sum(t["heard_s"] for t in turns if t["lang"] == t["want"]), 2),
            "first_sound_s": round(lag, 2) if lag is not None else None, "searches": searches,
            "keys": sorted(raw_keys), "notices": [str(n[1]) for n in ev.notices],
            "started_again": backend.fresh_sessions, "usage_rows": state["usage"],
            "usd": round(usd, 5), "want": wanted(case)}


async def main_async(args: argparse.Namespace) -> list[dict[str, Any]]:
    secrets = nsp.read_secrets()
    book = spending.Ledger(folder=Path(os.environ["VOXLING_HOME"]) / "ledger-probe")
    old = spending.use_ledger(book)
    results: list[dict[str, Any]] = []
    gate = asyncio.Semaphore(args.parallel)
    first, *rest = args.chain.split(",") if args.chain else [args.cases]
    chain = tuple(rest)

    async def go(case: str, voice: str, arm: str) -> None:
        async with gate:
            try:
                res = await asyncio.wait_for(run_one(case, voice, arm, full=args.full, limit=args.limit,
                                                     secrets=secrets, chain=chain), args.limit + 30 + 50 * len(chain))
            except Exception as exc:  # noqa: BLE001
                res = {"case": case, "voice": voice, "arm": arm, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
            results.append(res)
            if args.verbose:
                print(json.dumps(res, ensure_ascii=False)[:args.verbose], flush=True)

    try:
        for arm in args.arms.split(","):  # one arm at a time: an arm may change the prompt
            undo = _patch(arm)
            try:
                await asyncio.gather(*(go(case, voice, arm) for case in first.split(",")
                                       for voice in args.voices.split(",") for _ in range(args.n)))
            finally:
                undo()
    finally:
        spending.use_ledger(old)
    return results


def summarize(results: list[dict[str, Any]]) -> None:
    keys = list(dict.fromkeys((r["arm"], r["case"]) for r in results))
    for arm, case in keys:
        rows = [r for r in results if (r["arm"], r["case"]) == (arm, case) and "error" not in r and r["first"]]
        bad = [r for r in rows if r["first"] != r["want"]]
        lags = sorted(r["first_sound_s"] for r in rows if r["first_sound_s"] is not None)
        cost = sum(r.get("usd", 0.0) for r in results if (r["arm"], r["case"]) == (arm, case))
        errors = sum(1 for r in results if (r["arm"], r["case"]) == (arm, case) and "error" in r)
        print(f"{arm:12} {case:7} slipped {len(bad)}/{len(rows)}  searched {sum(bool(r['searches']) for r in rows)}  "
              f"first sound {statistics.median(lags) if lags else '-'} s  wrong heard "
              f"{sum(r['wrong_heard_s'] for r in rows):.2f} s in {sum(r['wrong_heard_s'] > 0 for r in rows)} runs, right "
              f"in {sum(r['right_heard_s'] > 0 for r in rows)}, started again {sum(r['started_again'] for r in rows)}"
              f"  ~${cost:.3f}" + (f"  errors {errors}" if errors else ""))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tts", action="store_true", help="make the spoken questions that are missing, then stop")
    p.add_argument("--arms", default="now")
    p.add_argument("--cases", default="btc")
    p.add_argument("--voices", default="eg,sa")
    p.add_argument("--n", type=int, default=3, help="runs for each case and voice")
    p.add_argument("--full", action="store_true")
    p.add_argument("--chain", default="", help="cases asked one after another in one conversation")
    p.add_argument("--limit", type=float, default=60.0)
    p.add_argument("--parallel", type=int, default=6)
    p.add_argument("--verbose", type=int, default=0, metavar="CHARS")
    p.add_argument("--out", default="")
    args = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    logging.getLogger("websockets").setLevel(logging.WARNING)
    if args.tts:
        make_voices([c for c in args.cases.split(",") if c] if args.cases != "all" else [])
        return 0
    results = asyncio.run(main_async(args))
    summarize(results)
    if args.out:
        old = json.loads(Path(args.out).read_text("utf-8")) if Path(args.out).exists() else []
        Path(args.out).write_text(json.dumps(old + results, ensure_ascii=False, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
