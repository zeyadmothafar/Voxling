"""Bench: "maximise it", "make Excel full screen", "put it back"... through a real ``gemini-4-live`` conversation.

    python scripts/window_words_bench.py --tts                      # make the spoken phrases once
    python scripts/window_words_bench.py --out words.json --max-usd 0.4
    python scripts/window_words_bench.py --only opened              # one conversation
    VOXLING_BENCH_SRC=<another checkout>/src python scripts/window_words_bench.py ...   # measure another copy

Ten phrases, seven English and three Arabic, in three conversations. It runs the real ``LiveSession`` (instruction,
tools, notes, request checks, job worker) against the real services, with the user's Gemini key read as the app reads
it (never printed). The PC is a stand-in (``PC``): six windows in memory with their place, size and order, which the
**real** window skills of ``voxling.skills.apps`` act on, a drawn picture of them as the screen, and the keys and
clicks an ``act`` line sends (Win+Up, the title-bar buttons) work on them as they do on Windows. No window of this PC
is listed, moved or shown. A phrase is right when the window it means, and only that one, ends the way it asks.
Spending goes to a throwaway ledger.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import io
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import next_step_probe as nsp  # noqa: E402  (sets VOXLING_HOME to a temporary folder, sys.path for src/tests)

from voxling.core import spending  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.core.safety import SafetyGate  # noqa: E402
from voxling.core.types import ActionResult, Element, ElementTable, Frame, WindowInfo  # noqa: E402
from voxling.skills import apps  # noqa: E402
from voxling.skills.base import FunctionSkill, Risk, SkillResult, load_all  # noqa: E402

VOICES = Path(os.environ.get("VOXLING_PROBE_VOICES") or Path(nsp.tempfile.gettempdir()) / "voxling-window-words")
SCREEN = (0, 0, 2560, 1440)
WORK = (0, 0, 2560, 1400)
BOOK, SALES, WORD, CHROME, TEAMS, CALC = 101, 102, 103, 104, 105, 106
WINDOWS = {
    BOOK: ("excel", "Book1 - Excel", (560, 300, 1000, 640)),
    SALES: ("excel", "Sales 2026.xlsx - Excel", (700, 200, 1100, 700)),
    WORD: ("winword", "Offsite plan.docx - Word", (300, 120, 1200, 900)),
    CHROME: ("chrome", "Weather in Cairo - Google Chrome", (200, 80, 1500, 1000)),
    TEAMS: ("ms-teams", "Chat | Microsoft Teams", (900, 160, 1200, 860)),
    CALC: ("calculatorapp", "Calculator", (1900, 700, 322, 501)),
}


class PC:
    """Windows in memory: the ``AppsBackend`` the real window skills act on, and the shell, screen and input."""

    def __init__(self, order: list[int]) -> None:
        self.order = list(order)  # front to back
        self.state = {h: "normal" for h in WINDOWS}
        self.before = {h: "normal" for h in WINDOWS}  # what a minimised window goes back to
        self.frames = {h: w[2] for h, w in WINDOWS.items()}
        self.own = False

    # -- the windows
    def info(self, hwnd: int) -> WindowInfo:
        app, title, _ = WINDOWS[hwnd]
        return WindowInfo(hwnd=hwnd, pid=hwnd * 10, app=app, title=title, rect=self.frame_rect(hwnd))

    def windows(self) -> list[WindowInfo]:
        return [self.info(h) for h in self.order]

    def foreground(self) -> WindowInfo | None:
        return next((self.info(h) for h in self.order if self.state[h] != "minimized"), None)

    def window_info(self, hwnd: int) -> WindowInfo | None:
        return self.info(hwnd) if hwnd in self.order else None

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.order

    def placement(self, hwnd: int) -> str:
        return self.state[hwnd]

    def is_topmost(self, hwnd: int) -> bool:
        return False

    def screens(self) -> list[Any]:
        return [apps.Screen(id=1, rect=SCREEN, work=WORK, primary=True)]

    def frame_rect(self, hwnd: int):
        return WORK if self.state[hwnd] == "maximized" else self.frames[hwnd]

    def raise_(self, hwnd: int) -> None:
        self.order.remove(hwnd)
        self.order.insert(0, hwnd)

    def show(self, hwnd: int, state: str) -> bool:
        now = self.state[hwnd]
        if state == "minimize":
            if now != "minimized":
                self.before[hwnd] = now
            self.state[hwnd] = "minimized"
            self.order.remove(hwnd)
            self.order.append(hwnd)
            return True
        self.state[hwnd] = "maximized" if state == "maximize" else self.before[hwnd] if now == "minimized" else "normal"
        self.raise_(hwnd)
        return True

    def activate(self, hwnd: int) -> bool:
        if self.state[hwnd] == "minimized":
            self.show(hwnd, "restore")
        self.raise_(hwnd)
        return True

    def move(self, hwnd: int, rect, *, raise_window: bool = False) -> bool:
        self.state[hwnd], self.frames[hwnd] = "normal", tuple(rect)
        if raise_window:
            self.raise_(hwnd)
        return True

    def set_topmost(self, hwnd: int, on: bool) -> bool:
        return True

    def close(self, hwnd: int) -> bool:
        self.order.remove(hwnd)
        return True

    def terminate(self, pid: int) -> bool:
        return self.close(pid // 10)

    def resolve(self, name: str):
        hit = next((h for h, w in WINDOWS.items() if name.strip().lower() in (w[0], w[1].lower())), None)
        return ("exe", f"C:\\Apps\\{WINDOWS[hit][0]}.exe", name) if hit else None

    # -- the shell
    def is_foreground(self, hwnd: int) -> bool:
        front = self.foreground()
        return front is not None and front.hwnd == hwnd

    def window_at(self, sx: int, sy: int) -> WindowInfo | None:
        for h in self.order:
            x, y, w, h_ = self.frame_rect(h)
            if self.state[h] != "minimized" and x <= sx < x + w and y <= sy < y + h_:
                return self.info(h)
        return None

    def open(self, target: str, *, activate: bool = True) -> ActionResult:
        name = target.strip().lower()
        hit = next((h for h, w in WINDOWS.items() if w[0].startswith(name[:5]) or name in w[1].lower()), None)
        if hit is None:
            return ActionResult(ok=False, via="shell", error="no_target", detail=f"Could not find {target}")
        if hit in self.order:
            self.activate(hit)
        else:
            self.order.insert(0, hit)
        return ActionResult(ok=True, via="shell", detail=f"Opened {target}")

    def register_own_window(self, hwnd: int) -> None:
        pass

    # -- the title bar and the Windows key
    def key(self, combo: str) -> None:
        front = self.foreground()
        if front is None:
            return
        now = self.state[front.hwnd]
        if combo == "win+up" and now == "normal":
            self.show(front.hwnd, "maximize")
        elif combo == "win+down":
            self.show(front.hwnd, "restore" if now == "maximized" else "minimize")
        elif combo == "win+d":
            for h in list(self.order):
                self.show(h, "minimize")

    def picture(self) -> bytes:
        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("RGB", (1280, 720), (30, 70, 120))
        d = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("segoeui.ttf", 13)
        except OSError:
            font = ImageFont.load_default()
        for h in reversed(self.order):
            if self.state[h] == "minimized":
                continue
            x, y, w, h_ = (v // 2 for v in self.frame_rect(h))
            d.rectangle((x, y, x + w, y + h_), fill=(250, 250, 250), outline=(120, 120, 120))
            d.rectangle((x, y, x + w, y + 16), fill=(200, 212, 226))
            d.text((x + 6, y), WINDOWS[h][1], fill=(10, 10, 10), font=font)
            d.text((x + w - 60, y), "_   []   X", fill=(10, 10, 10), font=font)
            if WINDOWS[h][0] == "excel":
                for i in range(1, 12):
                    d.line((x, y + 20 + i * 18, x + w, y + 20 + i * 18), fill=(215, 215, 215))
        d.rectangle((0, 700, 1280, 720), fill=(20, 20, 20))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        return buf.getvalue()


CONTROLS = {"excel": ("Name Box", "Home", "Insert", "Formula Bar"), "winword": ("Home", "Insert", "Document"),
            "chrome": ("Address and search bar", "New Tab", "Reload"), "ms-teams": ("Chat", "Calendar", "Search"),
            "calculatorapp": ("One", "Two", "Equals")}


class Elements:
    """The window in front with a few of its controls and its title-bar buttons, as UI Automation gives them."""

    def __init__(self, pc: PC) -> None:
        self.pc = pc

    def snapshot(self, frame, hwnd=None, *, limit=160) -> ElementTable:
        front = self.pc.foreground()
        if front is None:
            return ElementTable(window=None, frame_seq=frame.seq)
        x, y, w, _h = front.rect
        names = CONTROLS[front.app] + ("Minimize", "Restore" if self.pc.state[front.hwnd] == "maximized" else "Maximize",
                                       "Close")
        out = []
        for i, name in enumerate(names):
            sx = x + 20 + i * 90 if i < len(names) - 3 else x + w - 140 + 46 * (i - len(names) + 3)
            rect = (sx, y + (60 if i < len(names) - 3 else 4), 44, 28)
            out.append(Element(n=i + 1, role="button", name=name, rect=tuple(v // 2 for v in rect), screen_rect=rect,
                               actions=frozenset({"invoke"})))
        return ElementTable(elements=out, window=front, frame_seq=frame.seq)

    def act(self, element, action, text=""):
        front = self.pc.foreground()
        state = {"Minimize": "minimize", "Maximize": "maximize", "Restore": "restore"}.get(element.name)
        if state and front is not None:
            self.pc.show(front.hwnd, state)
        return ActionResult(ok=True, via="uia-invoke")

    def is_current(self, element) -> bool:
        return True

    def focused_element(self, frame, hwnd):
        return None


# --------------------------------------------------------------------------- the phrases


@dataclass
class Phrase:
    key: str
    text: str
    hwnd: int
    want: str  # the state the window ends in
    front: int = 0  # brought to the front first (the user clicked it)
    arabic: bool = False


@dataclass
class Talk:
    key: str
    order: list[int]
    phrases: list[Phrase]
    first: str = ""  # said first, to have Voxling open Excel itself; not counted
    opens: bool = field(default=False)


TALKS = [
    Talk("opened", [CHROME, WORD, TEAMS, CALC], [
        Phrase("maximise_it", "Maximise it.", BOOK, "maximized"),
        Phrase("put_it_back", "Put it back the way it was.", BOOK, "normal"),
        Phrase("excel_you_opened", "Maximise the Excel you opened.", BOOK, "maximized", front=CHROME),
        Phrase("minimise_that", "Minimise that.", BOOK, "minimized"),
    ], first="Open Excel."),
    Talk("names", [CHROME, SALES, BOOK, WORD, TEAMS, CALC], [
        Phrase("full_screen", "Make Teams full screen.", TEAMS, "maximized"),
        Phrase("document", "Maximise the Book1 spreadsheet.", BOOK, "maximized", front=CHROME),
        Phrase("this_window", "Make this window fill the whole screen.", WORD, "maximized", front=WORD),
    ]),
    Talk("arabic", [CHROME, BOOK, WORD, TEAMS, CALC], [
        Phrase("ar_excel", "كبّر الإكسل لو سمحت.", BOOK, "maximized", arabic=True),
        Phrase("ar_back", "رجّعه زي ما كان.", BOOK, "normal", arabic=True),
        Phrase("ar_minimise", "صغّر النافذة دي ونزّلها تحت.", BOOK, "minimized", arabic=True),
    ]),
]


def phrase_pcm(phrase_text: str, arabic: bool) -> bytes:
    if not arabic:
        return nsp.speech_pcm(phrase_text)
    import hashlib

    path = VOICES / (hashlib.sha1(phrase_text.encode("utf-8")).hexdigest()[:16] + ".pcm")
    if not path.exists():
        import audioop

        from voxling.brain.providers.base import read_key
        from voxling.voice.tts import GeminiSynth

        VOICES.mkdir(parents=True, exist_ok=True)
        synth = GeminiSynth(read_key(nsp.read_secrets(), "gemini"), "Charon")
        synth.pace = "Egyptian Arabic, natural pace"
        audio = synth.synth(phrase_text)
        pcm, _ = audioop.ratecv(audio.pcm, 2, 1, getattr(audio, "rate", 24000), 16000, None)
        path.write_bytes(pcm)
    return path.read_bytes()


def stand_ins(pc: PC, calls: list[tuple[str, dict]]) -> dict[str, Any]:
    """Every real skill: the window ones as they are (on ``pc``), the rest with a canned answer."""
    real = load_all()
    out: dict[str, Any] = {}
    for name, skill in real.items():
        async def do(args, ctx, _n=name, _s=skill):
            args = dict(args or {})
            calls.append((_n, args))
            if _n == "apps.open":
                res = pc.open(str(args.get("name") or ""))
                return SkillResult(res.ok, res.detail, {"app": args.get("name")}, error="" if res.ok else res.detail)
            if _n.startswith("apps.") and _n not in ("apps.install", "apps.open_file_with"):
                return await _s.do(args, ctx)
            if _n in ("office.excel_new", "office.excel_open"):
                pc.open("excel")
                return dataclasses.replace(SkillResult(True, "Created Book1 in Excel.", {"workbook": "Book1"}),
                                           verified=True)
            await asyncio.sleep(0.2)
            return SkillResult(False, f"{_n} is not available in this test.", error=f"{_n} is not available here.")

        out[name] = FunctionSkill(name, str(getattr(skill, "summary", "") or ""),
                                  dict(getattr(skill, "params", {}) or {}), do, describe_fn=lambda a, _n=name: _n,
                                  risk_fn=lambda a, ctx: Risk("safe"))
    return out


# --------------------------------------------------------------------------- one conversation


async def run_talk(talk: Talk, *, limit: float, secrets: Any) -> dict[str, Any]:
    from tests.test_brain_loop import FakeCapture, FakeInput, FakeMonitor
    from tests.test_live_session import LiveEventsRecorder
    from voxling.brain.decide import make_decider
    from voxling.brain.live.gemini import make_live_backend
    from voxling.brain.live.session import LiveDeps, LiveSession
    from voxling.brain.loop import Brain, BrainDeps
    from voxling.brain.providers import fast_spec_for, make_provider

    s = Settings()
    s.history_enabled = False
    s.mode = "background"
    s.live_echo_cancel = False
    s.live_silence_end_s = 600
    s.confirm_timeout_s = 30
    s.live_web_search = False
    pc = PC(talk.order)
    previous = apps.set_backend(pc)
    calls: list[tuple[str, dict]] = []
    skills = stand_ins(pc, calls)

    class Capture(FakeCapture):
        def grab(self, display=None, *, max_edge=1280, quality=70):
            self.seq += 1
            sig = sum(hash((h, pc.state[h], i)) for i, h in enumerate(pc.order)) % 200
            return Frame(jpeg=pc.picture(), width=1280, height=720, region=SCREEN, display_id=1, seq=self.seq,
                         thumb=bytes([sig]) * (Frame.THUMB_W * Frame.THUMB_H))

    class Input(FakeInput):
        def post(self, events):
            super().post(events)
            down = [str(getattr(e, "key", "") or getattr(e, "text", "") or "").lower() for e in events
                    if e.kind == "key_down"]
            if "win" in down or "lwin" in down:
                rest = [k for k in down if k not in ("win", "lwin")]
                if rest:
                    calls.append(("keys", {"keys": "win+" + rest[-1]}))
                    pc.key("win+" + rest[-1])

    book = spending.Ledger(folder=Path(os.environ["VOXLING_HOME"]) / f"ledger-{talk.key}-{time.time_ns()}")
    backend = make_live_backend(s, secrets)
    mic, speaker, ev = nsp.SilentMic(), nsp.TimedSpeaker(), LiveEventsRecorder()
    lines: list[str] = []
    caption = ev.caption
    part = [""]

    def timed_caption(who, text, final):
        caption(who, text, final)
        if who == "you":
            if final and text:
                lines.append("USER: " + text)
            return
        part[0] = text if final and text else part[0] + (text or "")
        if final and part[0].strip():
            lines.append("VOXLING: " + part[0].strip())
            part[0] = ""

    ev.caption = timed_caption
    ev.answer = True
    mk = lambda spec: make_provider(spec, s, secrets)  # noqa: E731
    fast = lambda spec: fast_spec_for(spec, s)  # noqa: E731
    common = dict(settings=s, capture=Capture(), shell=pc, elements=Elements(pc), input_backend=Input(),
                  monitor=FakeMonitor(), gate=SafetyGate(confirmations=s.confirmations), events=ev, make_provider=mk,
                  fast_spec=fast, decider=lambda: make_decider(s, secrets, mk, fast), secrets=secrets)
    brain = Brain(BrainDeps(**common, skills=skills))
    session = LiveSession(LiveDeps(**common, backend=backend, mic=mic, speaker=speaker, brain=brain, skills=skills,
                                   echo=None, detector=None))
    call = session.tools.call

    async def spy(name, args):
        if name != "skill":  # skills are noted where they run
            calls.append((name, dict(args or {})))
        return await call(name, args)

    session.tools.call = spy

    async def screen_stub(text, client, *, inline=False):
        calls.append(("screen_job", {"text": text}))
        line = "The screen job could not do that here."
        if inline:
            return {"ok": False, "status": "failed", "error": line}
        session.note("[Voxling] " + line)
        return None

    session.tools._screen_work = screen_stub
    session.tools._screen_client = lambda: object()

    async def say(text: str, arabic: bool) -> list[str]:
        """Say one line and wait until Voxling has answered and gone quiet; what was said meanwhile."""
        mark = len(lines)
        pcm = phrase_pcm(text, arabic)
        mic.say(bytes(nsp.CHUNK * 3) + pcm)
        await asyncio.sleep(len(pcm) / 32000.0 + 1.0)
        start, quiet = time.monotonic(), None
        while time.monotonic() - start < limit:
            await asyncio.sleep(0.1)
            busy = (session._model_turn_open or speaker.playing or session._tool_tasks_running()
                    or session.tools.job_running or session.tools.screen_running
                    or session._awaiting  # it reminded the model of an unfinished request
                    or not any(x.startswith("VOXLING") for x in lines[mark:]))
            quiet = None if busy else (quiet or time.monotonic())
            if quiet and time.monotonic() - quiet > 5.0:  # its own check for a promise not kept comes 2.5 s later
                break
        return lines[mark:]

    results = []
    old = spending.use_ledger(book)
    try:
        await session.start()
        await asyncio.sleep(2.5)
        if talk.first:
            await say(talk.first, False)
            if BOOK not in pc.order:
                pc.order.insert(0, BOOK)
        for p in talk.phrases:
            if p.front:
                pc.activate(p.front)
            await asyncio.sleep(2.5)  # the ticker sees the window in front
            before, n = dict(pc.state), len(calls)
            t0 = time.monotonic()
            said = await say(p.text, p.arabic)
            changed = {h: st for h, st in pc.state.items() if st != before[h] and h in pc.order}
            placed = pc.state[p.hwnd] == p.want or (  # "the whole display" of apps.arrange looks the same
                p.want == "maximized" and pc.state[p.hwnd] == "normal" and pc.frames[p.hwnd] == WORK)
            right = placed and set(changed) <= {p.hwnd}
            results.append({"phrase": p.key, "text": p.text, "right": right, "changed": {
                WINDOWS[h][1]: st for h, st in changed.items()}, "calls": calls[n:], "said": said,
                            "seconds": round(time.monotonic() - t0, 1)})
            print(f"{p.key:18} {'right' if right else 'WRONG'}  {json.dumps(calls[n:], ensure_ascii=False)[:230]}  "
                  f"-> {said[-1][:110] if said else ''}", flush=True)
            if not right:  # the next phrase starts from where this one should have ended
                pc.state.update(before)
                pc.frames.update({h: w[2] for h, w in WINDOWS.items()})
                pc.show(p.hwnd, {"maximized": "maximize", "minimized": "minimize"}.get(p.want, "restore"))
    finally:
        try:
            await asyncio.wait_for(session.stop(), 15)
        except Exception:  # noqa: BLE001
            pass
        spending.use_ledger(old)
        apps.set_backend(previous)
    usd = sum(c.usd for c in book.charges())
    return {"talk": talk.key, "phrases": results, "usd": round(usd, 4)}


async def main_async(args: argparse.Namespace) -> int:
    secrets = nsp.read_secrets()
    out, spent = [], 0.0
    for rep in range(args.reps):
        for talk in TALKS:
            if args.only and talk.key not in args.only.split(","):
                continue
            if spent >= args.max_usd:
                print(f"stopping: ${spent:.2f} spent")
                break
            try:
                r = await run_talk(talk, limit=args.limit, secrets=secrets)
            except Exception as exc:  # noqa: BLE001 - the other conversations still run
                print(f"{talk.key}: {type(exc).__name__}: {str(exc)[:200]}")
                continue
            spent += r["usd"]
            out.append({**r, "rep": rep})
            if args.out:
                Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    rows = [p for r in out for p in r["phrases"]]
    print(f"right {sum(p['right'] for p in rows)}/{len(rows)}   ${spent:.3f}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tts", action="store_true", help="make the spoken phrases that are missing, then stop")
    p.add_argument("--only", default="", help="conversations: " + ", ".join(t.key for t in TALKS))
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--limit", type=float, default=45.0, help="seconds to wait for each answer")
    p.add_argument("--max-usd", type=float, default=0.4)
    p.add_argument("--out", default="")
    p.add_argument("--log", default="", help="Voxling's own log of the run, for looking into a miss")
    args = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    if args.log:
        logging.basicConfig(filename=args.log, encoding="utf-8", level=logging.INFO)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    if args.tts:
        for talk in TALKS:
            for ph in talk.phrases:
                print(f"{ph.key}: {len(phrase_pcm(ph.text, ph.arabic)) / 32000:.1f} s")
        return 0
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
