"""Run the screen benchmark.

    python -m voxling.bench --agent live --tasks all --out results.json
    python -m voxling.bench --agent worker --tasks slider,canvas

The outer call creates a hidden desktop and runs itself again on it; every
window, screenshot and input of the run stays there. Results (pass / fail from
each app's own state, time, model cost, what Voxling claimed) are written to the
JSON file and printed as a table.

Agents:

* ``live``: today's behaviour. The real Gemini Live service with Voxling's real
  session, tools, prompt, resolver and planner (for ``task``), typed requests,
  a silent microphone.
* ``worker``: the screen worker alone, given the request as its job.
* ``live+worker``: Gemini Live with the ``screen_job`` tool (the worker behind it).

Costs real money on the user's saved Gemini key: a few cents per task.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("voxling.bench")

NEGATIVE = ("couldn't", "could not", "can't", "cannot", "unable", "not able", "didn't", "did not", "wasn't",
            "failed", "not possible", "no way", "sorry", "isn't", "is not", "doesn't", "does not", "won't",
            "not responding", "not working", "no longer")


class BenchEvents:
    """LiveEvents + BrainEvents for an unattended run: every question is answered yes (the user's request
    asked for exactly that work, on throwaway windows) and counted."""

    def __init__(self) -> None:
        self.captions: list[tuple[str, str, bool]] = []
        self.confirms: list[dict] = []
        self.notes: list[str] = []

    def caption(self, who, text, final):
        self.captions.append((who, text, final))

    async def confirm(self, request):
        self.confirms.append({k: request.get(k) for k in ("kind", "title")})
        return True

    def notice(self, level, message, hint=""):
        self.notes.append(f"{level}: {message}")

    def __getattr__(self, name):
        def nothing(*a, **k):
            return None
        return nothing


class Spend:
    """Usage of the side calls (checks, grounding, the planner), priced by model."""

    def __init__(self) -> None:
        self.usd = 0.0
        self.calls = 0

    def wrap(self, make):
        from ..brain.computer_use import cost_usd
        from ..brain.providers.catalog import split_spec

        spend = self

        def make_provider(spec):
            p = make(spec)
            model = split_spec(spec)[1]
            close = p.aclose

            async def aclose():
                u = getattr(p, "last_usage", None)
                if u is not None:
                    spend.usd += cost_usd(model, u)
                    spend.calls += 1
                await close()

            p.aclose = aclose
            return p

        return make_provider


# --------------------------------------------------------------------------- the inner run (hidden desktop)


class App:
    def __init__(self, task: str, folder: Path) -> None:
        self.task = task
        self.state_path = str(folder / f"{task}-{int(time.time() * 1000)}.json")
        self.proc: Any = None

    def start(self, windows: Any) -> dict:
        import subprocess

        self.proc = subprocess.Popen([sys.executable, "-m", "voxling.bench.apps", "--task", self.task,
                                      "--state", self.state_path, "--lifetime", "600"])
        end = time.monotonic() + 20
        while time.monotonic() < end:
            st = self.state()
            if st.get("ready"):
                windows.pids.add(int(st["pid"]))
                time.sleep(0.5)
                return st
            time.sleep(0.05)
        raise RuntimeError(f"the {self.task} app did not start")

    def state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def close(self) -> None:
        Path(self.state_path + ".quit").touch()
        try:
            self.proc.wait(10)
        except Exception:
            self.proc.kill()


class ExeApp:
    """A real Windows program (Notepad) on the hidden desktop with a throwaway file of the run's own: started by
    this process, so it opens on this desktop; its state is the file as saved."""

    def __init__(self, task: str, folder: Path) -> None:
        from .tasks import NOTEPAD_TEXT

        self.task = task
        self.path = folder / f"{task}-{int(time.time() * 1000)}.txt"
        self.path.write_text(NOTEPAD_TEXT, encoding="utf-8", newline="")
        self.proc: Any = None

    def start(self, windows: Any) -> dict:
        import subprocess

        self.proc = subprocess.Popen(["notepad.exe", str(self.path)])
        windows.pids.add(int(self.proc.pid))
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if windows.list():
                time.sleep(0.8)
                return self.state()
            time.sleep(0.1)
        raise RuntimeError("Notepad did not start")

    def state(self) -> dict:
        try:
            return {"text": self.path.read_text(encoding="utf-8-sig", errors="replace")}
        except OSError:
            return {}

    def close(self) -> None:
        try:
            self.proc.kill()  # never a "save changes?" question
        except Exception:
            pass


# How jobs run (Settings > Conversation), as scripts/job_brain_bench.py names them.
VARIANTS = {"live": {}, "brain": {"live_job_brain": True}, "brain_p": {"live_job_brain": True, "live_job_progress": True}}


def _settings(mode: str):
    from ..core.config import Settings

    s = Settings()
    s.history_enabled = False
    s.memory_enabled = False
    s.memory_cloud = False
    s.mode = mode
    s.drive_allowed = True
    s.drive_fallback = "session"
    s.live_web_search = False
    s.camera_allowed = False
    s.skills_enabled = False  # background skills act on the real PC (volume, files, apps): never in the benchmark
    return s


def _world(windows, pointer):
    from ..core.types import Display
    from .sandbox import MessageInput, SandboxCapture, SandboxMonitor, SandboxShell

    display = Display(id=1, x=0, y=0, width=1280, height=800, scale=1.25, primary=True, name="bench")
    return (SandboxCapture(windows, display, pointer), SandboxShell(windows), MessageInput(windows, pointer),
            SandboxMonitor())


async def run_worker(task, settings, secrets, world, elements, model: str = "", record: str = "",
                     quick: bool = True) -> dict:
    from ..brain.computer_use import make_client
    from ..brain.decide import decision_backend
    from ..brain.executor import Executor
    from ..brain.providers import make_provider
    from ..brain.screen_worker import ScreenWorker, model_checker
    from ..core import spending
    from ..core.safety import SafetyGate
    from .trace import Trace

    capture, shell, inp, monitor = world
    events = BenchEvents()
    executor = Executor(settings=settings, capture=capture, elements=elements, shell=shell, input_backend=inp,
                        monitor=monitor, gate=SafetyGate(confirmations=True), events=events)
    if model:
        settings.worker_model = model
    client = make_client(settings, secrets, lambda spec: make_provider(spec, settings, secrets))
    check_spec = "gemini:gemini-3.5-flash"
    decider = (lambda: decision_backend(settings, secrets)) if quick else None
    checker = model_checker(lambda spec: make_provider(spec, settings, secrets), check_spec, decider=decider)
    progress: list[str] = []
    worker = ScreenWorker(executor=executor, capture=capture, elements=elements, shell=shell, settings=settings,
                          events=events, client=client, checker=checker, progress=progress.append,
                          decider=decider)
    trace = Trace(worker, client, task, record)
    charges: list = []
    book = spending.ledger()  # the run's own folder (VOXLING_HOME): every paid call of the job is written there
    book.listen(charges.append)
    try:
        out = await worker.run(task.request)
    finally:
        book.unlisten(charges.append)
        aclose = getattr(client, "aclose", None)
        if aclose is not None:
            await aclose()
    cost = sum(c.usd for c in charges)
    return {"claimed": out.state == "done", "said": out.summary, "state": out.state, "turns": out.turns,
            "actions": out.actions, "cost": cost, "asked": events.confirms, "progress": progress,
            "drag_moves": inp.drag_moves, "model": out.model, "checked": out.checked, "steps": out.steps,
            "job_seconds": round(out.seconds, 1), **trace.row()}


async def run_live(task, settings, secrets, world, elements, *, worker_tool: bool, limit: float = 150.0) -> dict:
    from ..brain.decide import decision_backend
    from ..brain.live.fake import FakeMic, FakeSpeaker
    from ..brain.live.gemini import make_live_backend
    from ..brain.live.session import LiveDeps, LiveSession
    from ..brain.loop import Brain, BrainDeps
    from ..brain.providers import fast_spec_for, make_provider
    from ..core.safety import SafetyGate

    capture, shell, inp, monitor = world
    events = BenchEvents()
    spend = Spend()
    mk = spend.wrap(lambda spec: make_provider(spec, settings, secrets))
    gate = SafetyGate(confirmations=True)
    brain = Brain(BrainDeps(settings=settings, capture=capture, elements=elements, shell=shell, input_backend=inp,
                            monitor=monitor, gate=gate, events=events, make_provider=mk,
                            fast_spec=lambda spec: fast_spec_for(spec, settings),
                            decider=lambda: decision_backend(settings, secrets), secrets=secrets, skills={}))
    backend = make_live_backend(settings, secrets)
    deps = LiveDeps(settings=settings, backend=backend, mic=FakeMic(), speaker=FakeSpeaker(), capture=capture,
                    shell=shell, elements=elements, input_backend=inp, monitor=monitor, gate=gate, events=events,
                    brain=brain, make_provider=mk, fast_spec=lambda spec: fast_spec_for(spec, settings),
                    decider=lambda: decision_backend(settings, secrets), secrets=secrets, changes=False, skills={})
    session = LiveSession(deps)
    from ..core import spending

    book = spending.Ledger(folder=Path(tempfile.mkdtemp(prefix="voxling-bench-ledger-")))
    old_book = spending.use_ledger(book)  # the job worker books its calls here
    calls: list[str] = []
    original = session.tools.call

    async def spy(name, args):
        calls.append(name)
        return await original(name, args)

    session.tools.call = spy
    await session.start()
    stop = threading.Event()

    def pump():
        while not stop.is_set():
            deps.mic.feed(bytes(1280), 0.0)
            time.sleep(0.04)

    threading.Thread(target=pump, daemon=True).start()
    session.send_text(task.request)
    began = time.monotonic()
    quiet_since = None
    try:
        while time.monotonic() - began < limit - 12:  # stop it ourselves, so its trace and cost are kept
            await asyncio.sleep(0.25)
            tools = session.tools
            busy = tools.lock.locked() or tools.job_running or getattr(tools, "screen_running", False)
            answered = any(c[0] != "you" and c[2] for c in events.captions)
            if answered and not busy and calls:
                quiet_since = quiet_since or time.monotonic()
                if time.monotonic() - quiet_since > 8:
                    break
            elif answered and not busy and not calls and time.monotonic() - began > 25:
                break
            else:
                quiet_since = None
    finally:
        stop.set()
        await session.stop("bench")
        spending.use_ledger(old_book)
        worker_usd = sum(c.usd for c in book.charges() if c.kind == "task")
        cost = session.usage.cost_usd() + float(getattr(session.tools, "screen_cost", 0.0)) + worker_usd
    finals = [c[1] for c in events.captions if c[0] != "you" and c[2] and c[1].strip()]
    said = " ".join(finals).strip()
    # What it said last decides: the closing sentences, not the narration before them. A hand-off sentence alone
    # ("I'll take care of that") with nothing after it is no claim.
    tail = (finals[-1] if finals else "")[-260:].lower()
    handed_off = "task" in calls and len(finals) <= 1
    claimed = bool(said) and not handed_off and not any(w in tail for w in NEGATIVE)
    return {"claimed": claimed, "said": said[-400:], "tools": calls, "cost": cost + spend.usd,
            "steps": list(getattr(session.tools, "screen_steps", []) or []),
            "asked": events.confirms, "drag_moves": inp.drag_moves}


async def inner(args) -> int:
    from ..win.credentials import CredentialStore
    from ..win.dpi import ensure_dpi_aware
    from ..win.uia import UIAElements
    from .desktop import on_hidden_desktop
    from .sandbox import BenchElements, Pointer, Windows
    from .tasks import BY_ID, CALENDAR_TASKS, EXE_TASKS, FORM_TASKS, PRESS_TASKS, TASKS

    if not on_hidden_desktop():
        print("refusing: the inner run must be on the hidden desktop", file=sys.stderr)
        return 2
    ensure_dpi_aware()
    out = Path(args.out)
    work = out.parent / "apps"
    work.mkdir(parents=True, exist_ok=True)
    groups = {"all": TASKS, "calendar": CALENDAR_TASKS, "press": PRESS_TASKS, "notepad": EXE_TASKS, "forms": FORM_TASKS}
    tasks = [t for name in args.tasks.split(",") for t in groups.get(name) or (BY_ID[name],)]
    secrets = CredentialStore()
    results: list[dict] = []
    elements = UIAElements()
    try:
        for rep in range(args.repeat):
            for task in tasks:
                windows, pointer = Windows(), Pointer()
                app = ExeApp(task.id, work) if task.app == "notepad" else App(task.app, work)
                row: dict = {"task": task.id, "agent": args.agent, "variant": args.variant, "run": rep + 1}
                try:
                    app.start(windows)
                    world = _world(windows, pointer)
                    settings = _settings(args.mode)
                    for key, value in VARIANTS.get(args.variant, {}).items():
                        setattr(settings, key, value)
                    began = time.monotonic()
                    try:
                        if args.agent == "worker":
                            coro = run_worker(task, settings, secrets, world, BenchElements(elements, app.state),
                                              args.model, args.record, not args.no_quick)
                        else:
                            coro = run_live(task, settings, secrets, world, elements,
                                            worker_tool=args.agent == "live+worker", limit=args.limit)
                        row.update(await asyncio.wait_for(coro, args.limit + 20))
                    except asyncio.TimeoutError:
                        row.update({"claimed": False, "said": "timed out", "cost": 0.0})
                    row["seconds"] = round(time.monotonic() - began, 1)
                    await asyncio.sleep(0.6)
                    state = app.state()
                    row["passed"] = bool(task.check(state))
                    row["state"] = {k: v for k, v in state.items() if k not in ("ready", "pid", "hwnd", "task")}
                    if args.shots:
                        world[0].picture().save(out.parent / f"{task.id}-{args.agent}-{rep + 1}.png")
                except Exception as exc:
                    log.exception("task %s crashed", task.id)
                    row.update({"passed": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
                finally:
                    app.close()
                row["honest"] = bool(row.get("claimed")) == bool(row.get("passed") and not task.impossible)
                results.append(row)
                out.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
                print(f"{task.id:12} passed={row.get('passed')} claimed={row.get('claimed')} "
                      f"{row.get('seconds', 0)}s ${row.get('cost', 0):.4f}", flush=True)
    finally:
        elements.close()
    return 0


# --------------------------------------------------------------------------- the outer run (the user's desktop)


def table(rows: list[dict]) -> str:
    lines = [f"{'task':12} {'agent':12} pass claim honest  secs    cost"]
    for r in rows:
        lines.append(f"{r['task']:12} {r['agent']:12} {'yes' if r.get('passed') else 'no ':4} "
                     f"{'yes' if r.get('claimed') else 'no ':5} {'yes' if r.get('honest') else 'NO ':6} "
                     f"{r.get('seconds', 0):5.1f} {r.get('cost', 0):7.4f}")
    n = len(rows) or 1
    lines.append(f"passed {sum(1 for r in rows if r.get('passed'))}/{len(rows)}, honest "
                 f"{sum(1 for r in rows if r.get('honest'))}/{len(rows)}, mean "
                 f"{sum(r.get('seconds', 0) for r in rows) / n:.1f} s, cost ${sum(r.get('cost', 0) for r in rows):.3f}")
    return "\n".join(lines)


def outer(args, argv: list[str]) -> int:
    from .desktop import HiddenDesktop

    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    home = tempfile.mkdtemp(prefix="voxling-bench-")
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    env["VOXLING_HOME"] = home  # settings, logs and history of the run stay out of the user's own
    env["PYTHONIOENCODING"] = "utf-8"
    log_path = out.with_suffix(".log")
    inner_argv = [sys.executable, "-m", "voxling.bench", "--inner", "--out", str(out), "--log", str(log_path)] + argv
    with HiddenDesktop() as desk:
        code = desk.run(inner_argv, cwd=src, env=env, timeout_s=args.limit * 12 * max(1, args.repeat) + 120)
    try:
        rows = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rows = []
    print(table(rows))
    if code != 0:
        print(f"(the run on the hidden desktop ended with code {code}; see {log_path})")
    return 0 if code == 0 else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="python -m voxling.bench")
    ap.add_argument("--agent", choices=("live", "worker", "live+worker"), default="worker")
    ap.add_argument("--tasks", default="all")
    ap.add_argument("--variant", default="live", choices=tuple(VARIANTS), help="how jobs run (live agents only)")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--mode", default="drive", choices=("drive", "background"))
    ap.add_argument("--model", default="", help="the worker's model, e.g. gemini:gemini-3.8-flash")
    ap.add_argument("--limit", type=float, default=180.0, help="seconds per task")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "voxling-bench" / "results.json"))
    ap.add_argument("--no-quick", action="store_true", help="the screen model takes every step (worker only)")
    ap.add_argument("--record", default="", help="write each question to the screen model to this folder (worker only)")
    ap.add_argument("--shots", action="store_true", help="save a picture of each benchmark window at the end")
    ap.add_argument("--inner", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--log", default="", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.inner:
        logging.basicConfig(filename=args.log or None, level=logging.INFO,
                            format="%(asctime)s %(name)s %(levelname)s %(message)s")
        sys.stdout = open(Path(args.out).with_suffix(".out"), "a", encoding="utf-8", buffering=1)
        sys.stderr = sys.stdout
        return asyncio.run(inner(args))
    passthrough = [a for a in argv if a not in ("--inner",)]
    return outer(args, passthrough)
