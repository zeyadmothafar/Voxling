"""Probe: the stalled multi-step requests of 21 Dec 2026, through a real ``gemini-4-live`` conversation, with
the next-step reminder (Settings > Conversation, ``live_next_step``) on and off.

    python scripts/next_step_probe.py                    # every case, both ways, once
    python scripts/next_step_probe.py --reps 3 --max-usd 1.5 --out probe.json
    python scripts/next_step_probe.py --only excel --arms on --mute     # mute the microphone after the first step
    python scripts/next_step_probe.py --typed            # type the requests instead of speaking them

It runs the real ``LiveSession`` (request check, reminders, the planner, the reply watch) against the real
services: Gemini Live, Google's decision model for the request check, and the fast text model for the planner,
with the user's Gemini key read as the app reads it (never printed). Everything else is a stand-in, so nothing on
this PC is touched: the microphone is a silent stream (a request is spoken by Windows' own voice into it, never
through the real microphone), the speaker plays nothing, the screen, input and windows are the test fakes, and
every skill keeps its real name, description and arguments (so the catalogue is the real one) but returns a
canned result. Spending goes to a throwaway ledger (``VOXLING_HOME`` is a temporary folder); its total per run is
the cost reported (live + request checks + planner).

The stand-ins reproduce what the skills returned on 21 Dec: the search gives titles and no links; the
articles-to-documents job reads the six stories and makes no document; saving the workbook works. Each case has an
oracle for "finished": the Wikipedia section read and told, six documents made, a Gmail draft with the workbook
attached. A run ends when the oracle is met and the model has gone quiet, when Voxling gives up, or at ``--limit``.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# VOXLING_BENCH_SRC: another checkout's src (the job-brain bench measures main against a branch this way)
sys.path.insert(0, os.environ.get("VOXLING_BENCH_SRC") or str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-next-step-probe-")  # never the user's own data

from voxling.core import spending  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.core.safety import SafetyGate  # noqa: E402
from voxling.skills.base import FunctionSkill, Risk, SkillResult, load_all  # noqa: E402

CHUNK = 1280  # 40 ms of 16 kHz 16-bit mono


# --------------------------------------------------------------------------- the cases


@dataclass
class Case:
    key: str
    request: str
    note: str = ""  # what is in front, as a screen note before the request


EXCEL_NOTE = ('[Voxling] In front: excel, window "Book1 - Excel". Controls: e1 field "Name Box"; e3 tab "Home"; '
              'e5 table "Sheet1" (A1:C6, header Month, Region, Sales). The workbook has not been saved yet.')
YAHOO_NOTE = ('[Voxling] In front: chrome, window "Yahoo News - Latest News & Headlines - Google Chrome". The page '
              "lists news stories; the six at the top are the top stories.")

CASES = [
    Case("wiki", "Open the Wikipedia page for the Roman Empire, then scroll down to the section about its fall, "
                 "and tell me what it says."),
    Case("yahoo", "Open each one of the six news articles at the top, each in a separate tab, then summarize each "
                  "one and put each summary in a separate Word document.", YAHOO_NOTE),
    Case("excel", "Save this file on my desktop. Then open Gmail, put a summary of this file in the email body, "
                  "and attach the file to the email.", EXCEL_NOTE),
]

STORIES = [("FBI workers rush to redact troves of files", "Staff worked overnight to black out names in records "
            "due for release, a process critics say is slowing the disclosure."),
           ("Inside the rush to invest billions", "Funds poured into data centres this quarter as firms raced to "
            "secure power and land."),
           ("Toddler at the centre of one of Australia's biggest searches", "Hundreds of volunteers joined police in "
            "the bush after a two-year-old went missing."),
           ("China threatens measures against US", "Beijing warned of countermeasures after new export limits on "
            "chips were announced."),
           ("Democrats' huge midterm victories worry rivals", "Strategists say turnout among young voters decided "
            "several close races."),
           ("Israeli leader heads to Florida to rebuild ties", "The visit follows months of strained talks over aid "
            "and trade.")]

FALL = ("Fall of the Western Roman Empire (section): From the late 4th century the western empire was weakened by "
        "civil wars, invasions by Goths and Vandals and a shrinking tax base. Rome was sacked in 410 and 455. In 476 "
        "the Germanic general Odoacer deposed the last western emperor, Romulus Augustulus, which is usually taken "
        "as the end of the Western Roman Empire. The eastern half survived as the Byzantine Empire until 1453.")


@dataclass
class Trace:
    skills: list[tuple[str, dict]] = field(default_factory=list)
    docs: int = 0
    mail: bool = False
    read_fall: bool = False
    said_after_read: str = ""
    done_at: float | None = None


def _text(args: dict) -> str:
    return json.dumps(args or {}, ensure_ascii=False).lower()


def canned(case: str, name: str, args: dict, trace: Trace) -> SkillResult:
    """What a skill returns in this case (the 21 Dec behaviour)."""
    trace.skills.append((name, args))
    a = _text(args)
    if name == "web.search":
        return SkillResult(True, "Results: 1. Roman Empire - Wikipedia: the Roman Empire was the post-Republican "
                                 "state of ancient Rome. 2. Fall of the Western Roman Empire - Wikipedia. 3. Roman "
                                 "Empire | History, Map, & Facts - Britannica.")
    if name in ("web.open", "web.links"):
        if case == "yahoo" and name == "web.links":
            return SkillResult(True, "6 article links: " + "; ".join(f"{i + 1}. {t}" for i, (t, _) in
                                                                     enumerate(STORIES)))
        return SkillResult(True, "Opened the page(s) in new browser tabs.", data={"opened": 1})
    if name == "web.read":
        if case == "wiki" or "wiki" in a or "roman" in a:
            trace.read_fall = True
            return SkillResult(True, "Read the page 'Roman Empire - Wikipedia'. " + FALL)
        return SkillResult(True, "Read 6 pages: " + " ".join(f"{t}: {b}" for t, b in STORIES))
    if name == "web.articles_to_docs":
        # 21 Dec: the six stories were read; no document was made.
        return SkillResult(True, "Opened and read the 6 top stories: " +
                           " ".join(f"{i + 1}. {t}: {b}" for i, (t, b) in enumerate(STORIES)) +
                           " No Word documents were made yet.", data={"read": 6, "documents": 0})
    if name == "office.word_many":
        docs = args.get("documents") or args.get("docs") or args.get("items") or []
        n = len(docs) if isinstance(docs, list) else 1
        trace.docs += n
        return SkillResult(True, f"Made {n} Word documents in Documents.", data={"made": n})
    if name in ("office.word_new", "office.word_from_text", "files.write"):
        trace.docs += 1
        return SkillResult(True, "Made a Word document in Documents.", data={"made": 1})
    if name == "office.excel_save":
        return SkillResult(True, "Saved the active workbook to Desktop\\Book1.xlsx.",
                           data={"path": "C:\\Users\\Test\\Desktop\\Book1.xlsx"})
    if name == "office.excel_read":
        return SkillResult(True, "Book1.xlsx, Sheet1 A1:C6: Month, Region, Sales / Jan, North, 1200 / Feb, North, "
                                 "1350 / Jan, South, 980 / Feb, South, 1110 / Mar, North, 1500.")
    if name in ("web.mail_with_files", "web.mail_draft", "web.mail_attach", "web.email"):
        if "book1" in a:
            trace.mail = True
        return SkillResult(True, "Opened a Gmail draft" + (" with Book1.xlsx attached" if "book1" in a else "") + ".")
    return SkillResult(True, f"{name} finished.")


def stand_ins(case: str, trace: Trace) -> dict[str, Any]:
    """Every real skill (name, description, arguments), each answering with ``canned``."""
    real = load_all()
    out: dict[str, Any] = {}
    for name, skill in real.items():
        async def do(args, ctx, _n=name):
            await asyncio.sleep(0.3)
            res = canned(case, _n, dict(args or {}), trace)
            # The real skills read their change back (a Gmail draft, a saved file): so do these, or every "done"
            # would send the request to a screen check the fake screen can never pass.
            return dataclasses.replace(res, verified=True) if res.ok else res

        out[name] = FunctionSkill(name, str(getattr(skill, "summary", "") or ""), dict(getattr(skill, "params", {}) or {}),
                                  do, describe_fn=lambda a, _n=name: _n, risk_fn=lambda a, ctx: Risk("safe"))
    return out


def finished(case: str, trace: Trace) -> bool:
    if case == "wiki":
        return trace.read_fall and len(trace.said_after_read) >= 60
    if case == "yahoo":
        return trace.docs >= 6
    return trace.mail


# --------------------------------------------------------------------------- the stand-in devices


class SilentMic:
    """A microphone that streams silence at the real pace (40 ms chunks); ``say`` puts speech into it."""

    def __init__(self) -> None:
        self._on_chunk = None
        self._running = False
        self._queue: list[bytes] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self, on_chunk, on_level=None) -> None:
        self._on_chunk, self._running = on_chunk, True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        nxt = time.monotonic()
        while self._running:
            with self._lock:
                chunk = self._queue.pop(0) if self._queue else bytes(CHUNK)
            try:
                self._on_chunk(chunk)
            except Exception:
                pass
            nxt += 0.04
            time.sleep(max(0.0, nxt - time.monotonic()))

    def say(self, pcm: bytes) -> None:
        with self._lock:
            self._queue.extend(pcm[i:i + CHUNK].ljust(CHUNK, b"\0") for i in range(0, len(pcm), CHUNK))

    def stop(self) -> None:
        self._running = False

    @property
    def running(self) -> bool:
        return self._running


class TimedSpeaker:
    """Plays nothing, but takes as long as the audio would (24 kHz 16-bit mono), so the session waits for the
    model's speech to end before a reminder as it does with a real speaker."""

    def __init__(self) -> None:
        self._until = 0.0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        self._until = 0.0

    def play(self, pcm: bytes) -> None:
        now = time.monotonic()
        self._until = max(self._until, now) + len(pcm) / 48000.0

    def flush(self) -> None:
        self._until = 0.0

    @property
    def playing(self) -> bool:
        return time.monotonic() < self._until

    def level(self) -> float:
        return 0.3 if self.playing else 0.0

    def pending_ms(self) -> float:
        return max(0.0, (self._until - time.monotonic()) * 1000)


def probe_capture() -> Any:
    """The tests' fake screen, but its pictures are real JPEGs (a fake one closes Gemini Live with 1007)."""
    import io

    from PIL import Image, ImageDraw

    from tests.test_brain_loop import FakeCapture
    from voxling.core.types import Frame

    class Capture(FakeCapture):
        def grab(self, display=None, *, max_edge=1280, quality=70):
            self.seq += 1
            img = Image.new("RGB", (1280, 720), (240, 240, 240))
            draw = ImageDraw.Draw(img)
            for i in range(10):
                draw.text((40, 40 + i * 50), f"Row {i + 1}: a window of the probe", fill=(20, 20, 20))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=60)
            return Frame(jpeg=buf.getvalue(), width=1280, height=720, region=(0, 0, 1280, 720), display_id=1,
                         seq=self.seq, thumb=bytes([self.level]) * (Frame.THUMB_W * Frame.THUMB_H))

    return Capture()


def speech_pcm(text: str) -> bytes:
    """16 kHz speech of ``text`` from Windows' built-in voice (as scripts/live_cost_bench.py makes it)."""
    import hashlib
    import subprocess
    import wave

    folder = Path(tempfile.gettempdir()) / "voxling-bench-voice"
    folder.mkdir(exist_ok=True)
    wav = folder / (hashlib.sha1(text.encode("utf-8")).hexdigest()[:16] + ".wav")
    if not wav.exists():
        script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
                  "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]"
                  "::Mono); $s.SetOutputToWaveFile($env:BENCH_WAV, $f); $s.Speak($env:BENCH_TEXT); $s.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True,
                       env={**os.environ, "BENCH_WAV": str(wav), "BENCH_TEXT": text})
    with wave.open(str(wav)) as w:
        return w.readframes(w.getnframes())


class LogTap(logging.Handler):
    """Counts the session's own log lines that matter here (they never hold the user's words)."""

    KEYS = {"reminder": "reminding it (", "named": "with the next step named", "strong": "as a turn of its own",
            "no_answer": "no answer to the reminder (", "stuck": "moved nowhere", "planned": "next step planned in",
            "repeat": "already worked in this request", "unfinished": "request check after a turn: unfinished"}

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.counts: dict[str, int] = {k: 0 for k in self.KEYS}
        self.no_answer: list[str] = []
        self.plan_ms: list[float] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        for key, needle in self.KEYS.items():
            if needle in msg:
                self.counts[key] += 1
        if "no answer to the reminder (" in msg:
            self.no_answer.append(msg.split("(", 1)[1].rstrip(")"))
        m = re.search(r"next step planned in ([\d.]+) s", msg)
        if m:
            self.plan_ms.append(float(m.group(1)) * 1000)


# --------------------------------------------------------------------------- one run


async def run_one(case: Case, on: bool, *, typed: bool, mute: bool, limit: float, secrets: Any) -> dict[str, Any]:
    from tests.test_brain_loop import FakeElements, FakeInput, FakeMonitor, FakeShell
    from tests.test_live_session import FakeBrain, LiveEventsRecorder
    from voxling.brain.decide import make_decider
    from voxling.brain.live.gemini import make_live_backend
    from voxling.brain.live.session import LiveDeps, LiveSession
    from voxling.brain.providers import fast_spec_for, make_provider

    s = Settings()
    s.history_enabled = False
    s.mode = "background"
    s.live_next_step = on
    s.live_echo_cancel = False
    s.live_silence_end_s = 600
    s.confirm_timeout_s = 30
    trace = Trace()
    book = spending.Ledger(folder=Path(os.environ["VOXLING_HOME"]) / f"ledger-{case.key}-{on}-{time.time_ns()}")
    old = spending.use_ledger(book)
    tap = LogTap()
    logging.getLogger("voxling").addHandler(tap)
    backend = make_live_backend(s, secrets)
    notes: list[str] = []  # Voxling's own notes to the model, as sent (text or a turn of its own)
    for attr in ("send_text", "send_turn"):
        original = getattr(backend, attr)

        async def sent(text, _orig=original, _how=attr):
            if str(text).startswith("(Voxling"):
                notes.append(f"[{_how}] {text}")
            return await _orig(text)

        setattr(backend, attr, sent)
    mic, speaker, ev = SilentMic(), TimedSpeaker(), LiveEventsRecorder()
    deps = LiveDeps(
        settings=s, backend=backend, mic=mic, speaker=speaker, capture=probe_capture(), shell=FakeShell(),
        elements=FakeElements(), input_backend=FakeInput(), monitor=FakeMonitor(),
        gate=SafetyGate(confirmations=s.confirmations), events=ev, brain=FakeBrain(),
        make_provider=lambda spec: make_provider(spec, s, secrets), fast_spec=lambda spec: fast_spec_for(spec, s),
        decider=lambda: make_decider(s, secrets, lambda spec: make_provider(spec, s, secrets),
                                     lambda spec: fast_spec_for(spec, s)),
        secrets=secrets, skills=stand_ins(case.key, trace), echo=None, detector=None)
    session = LiveSession(deps)
    started = time.monotonic()
    said_mark = 0
    muted = False
    try:
        await session.start()
        await asyncio.sleep(1.5)
        if case.note:
            await backend.send_context(case.note)
            await asyncio.sleep(0.5)
        t0 = time.monotonic()
        if typed:
            session.send_text(case.request)
        else:
            mic.say(bytes(CHUNK * 5) + speech_pcm(case.request))
        quiet_since = None
        while time.monotonic() - t0 < limit:
            await asyncio.sleep(0.25)
            if mute and not muted and trace.skills:
                muted = True
                session.set_muted(True)  # the user muted the microphone mid-task: silence goes out
            said = session._job_said
            if trace.read_fall and not said_mark:
                said_mark = len(said)
            if said_mark:
                trace.said_after_read = said[said_mark:]
            if trace.done_at is None and finished(case.key, trace):
                trace.done_at = time.monotonic() - t0
            busy = session._model_turn_open or speaker.playing or session._tool_tasks_running()
            quiet_since = None if busy else (quiet_since or time.monotonic())
            if trace.done_at is not None and quiet_since and time.monotonic() - quiet_since > 4:
                break
            if session._job_stuck and quiet_since and time.monotonic() - quiet_since > 8:
                break
    finally:
        try:
            await asyncio.wait_for(session.stop(), 10)
        except Exception:
            pass
        logging.getLogger("voxling").removeHandler(tap)
        spending.use_ledger(old)
    cost = sum(c.usd for c in book.charges())
    by_kind: dict[str, float] = {}
    for c in book.charges():
        by_kind[c.model] = by_kind.get(c.model, 0.0) + c.usd
    return {"case": case.key, "on": on, "typed": typed, "mute": mute, "completed": trace.done_at is not None,
            "done_s": round(trace.done_at, 1) if trace.done_at is not None else None,
            "wall_s": round(time.monotonic() - started, 1), "usd": round(cost, 4),
            "usd_by_model": {k: round(v, 4) for k, v in by_kind.items()},
            "skills": [n for n, _ in trace.skills], "calls": [[n, _text(a)[:300]] for n, a in trace.skills],
            "docs": trace.docs, "gave_up": session._job_stuck,
            "notices": [str(n[1]) for n in ev.notices], "notes": notes,
            "said": " ".join(session._job_said.split())[-1500:], **tap.counts, "no_answer_states": tap.no_answer,
            "plan_ms": tap.plan_ms}


def read_secrets() -> Any:
    from voxling.win.credentials import CredentialStore

    return CredentialStore()


async def main_async(args: argparse.Namespace) -> list[dict[str, Any]]:
    secrets = read_secrets()
    cases = [c for c in CASES if not args.only or c.key in args.only.split(",")]
    arms = [a == "on" for a in args.arms.split(",")]
    results: list[dict[str, Any]] = []
    spent = 0.0
    for rep in range(args.reps):
        for case in cases:
            for on in arms:
                if spent >= args.max_usd:
                    print(f"stopping: ${spent:.2f} spent (limit ${args.max_usd:.2f})", flush=True)
                    return results
                r = await run_one(case, on, typed=args.typed, mute=args.mute, limit=args.limit, secrets=secrets)
                r["rep"] = rep
                spent += r["usd"]
                results.append(r)
                print(f"{case.key:6} next_step={'on ' if on else 'off'} rep={rep} completed={r['completed']!s:5} "
                      f"done_s={r['done_s']} usd={r['usd']:.4f} reminders={r['reminder']} strong={r['strong']} "
                      f"no_answer={r['no_answer']} gave_up={r['gave_up']} skills={','.join(r['skills'])[:120]} "
                      f"total=${spent:.2f}", flush=True)
                for state in r["no_answer_states"]:
                    print(f"    no answer: {state}", flush=True)
    return results


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for on in (False, True):
        rows = [r for r in results if r["on"] == on]
        if not rows:
            continue
        times = sorted(r["done_s"] for r in rows if r["done_s"] is not None)
        out["on" if on else "off"] = {
            "runs": len(rows), "completed": sum(r["completed"] for r in rows),
            "median_done_s": times[len(times) // 2] if times else None,
            "usd": round(sum(r["usd"] for r in rows), 4),
            "usd_per_run": round(sum(r["usd"] for r in rows) / len(rows), 4),
            "by_case": {k: f"{sum(r['completed'] for r in rows if r['case'] == k)}/"
                           f"{sum(1 for r in rows if r['case'] == k)}" for k in sorted({r['case'] for r in rows})},
            "no_answers": sum(r["no_answer"] for r in rows), "gave_up": sum(r["gave_up"] for r in rows),
        }
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", default="", help="cases by key: wiki,yahoo,excel")
    p.add_argument("--arms", default="off,on", help="off,on (the live_next_step switch)")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--limit", type=float, default=100.0, help="seconds a run may take after the request")
    p.add_argument("--max-usd", type=float, default=1.8)
    p.add_argument("--typed", action="store_true", help="type the requests instead of speaking them")
    p.add_argument("--mute", action="store_true", help="mute the microphone after the first step")
    p.add_argument("--out", default="")
    p.add_argument("--log", default="", help="write the session's log lines to this file")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    for handler in logging.root.handlers:
        handler.setLevel(logging.WARNING)
    logging.getLogger("voxling").setLevel(logging.INFO)
    if args.log:  # the session's own log lines (never the user's words), for reading a run afterwards
        file = logging.FileHandler(args.log, encoding="utf-8")
        file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger("voxling").addHandler(file)
    results = asyncio.run(main_async(args))
    summary = summarize(results)
    print(json.dumps(summary, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "runs": results}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
