"""Probe: "create an event tomorrow at 4 pm called X" with a calendar in front, through a real ``gemini-4-live``
conversation, after the 21 Dec failure (Live clicked and typed through the Teams calendar; the event landed on
Monday at the wrong time).

    python scripts/calendar_event_probe.py                       # every case once
    python scripts/calendar_event_probe.py --reps 2 --max-usd 1 --out probe.json
    python scripts/calendar_event_probe.py --only teams --typed

Built on ``scripts/next_step_probe.py``: the real ``LiveSession`` against the real services, with the user's Gemini
key read as the app reads it (never printed), and stand-ins for everything on this PC (a silent microphone that
Windows' own voice speaks into, a speaker that plays nothing, the tests' fake screen and input). Every skill keeps
its real name, description and arguments; all but the calendar skills answer with a canned result. The calendar
skills (office.calendar_event, web.calendar) run their REAL code, with these seams replaced: the window in front is
the case's (Teams or Chrome), links are recorded instead of opened, classic Outlook is "not set up", and "Teams"
fills its form from the recorded link (as the real app does) for the read-back. No calendar, Teams, Outlook or
browser of the user's is touched, and nothing is created anywhere.

A run is right when exactly one form was opened with the asked title, day and start time, and the model never
acted on the screen (act/find) for it.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-calendar-probe-")  # never the user's own data
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import next_step_probe as base  # noqa: E402
from voxling.core import spending  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.core.safety import SafetyGate  # noqa: E402
from voxling.skills import browsers, events, office, web  # noqa: E402
from voxling.skills.base import FunctionSkill, Risk, SkillResult, load_all  # noqa: E402

TEAMS_NOTE = ('[Voxling] In front: ms-teams, window "Calendar | Microsoft Teams". Controls: e1 button "Create a new '
              'event"; e2 button "Go to previous day"; e3 button "Go to next day December 22, 2026"; e4 button "Today"; '
              'e5 group "Mon, Dec 21, 2026". The window is a web view: its text cannot be read.')
GMAIL_NOTE = ('[Voxling] In front: chrome, window "Inbox - Gmail - Google Chrome". Controls: e1 link "Inbox"; '
              'e2 button "Compose"; e3 button "Google apps".')


@dataclass
class Case:
    key: str
    request: str
    note: str
    front: Any
    title: str
    hour: int
    typed: bool = False


CASES = [
    Case("teams", "Create a new event for tomorrow Tuesday at 4 p.m. and name it dummy event.", TEAMS_NOTE,
         SimpleNamespace(hwnd=5, app="ms-teams", title="Calendar | Microsoft Teams", own=False), "dummy event", 16),
    Case("gmail", "Open my Gmail calendar and add an event at 4 p.m. tomorrow. Call it dummy event.", GMAIL_NOTE,
         SimpleNamespace(hwnd=6, app="chrome", title="Inbox - Gmail - Google Chrome", own=False), "dummy event", 16),
    Case("arabic", "أنشئ حدثاً غداً الساعة 4 العصر باسم اجتماع الفريق", TEAMS_NOTE,
         SimpleNamespace(hwnd=5, app="ms-teams", title="Calendar | Microsoft Teams", own=False), "اجتماع الفريق", 16,
         typed=True),
]


@dataclass
class Trace:
    skills: list[tuple[str, dict]] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    results: list[dict] = field(default_factory=list)
    done_at: float | None = None


def link_facts(link: str) -> tuple[str, str]:
    """(title, start as YYYY-MM-DD HH:MM local) from a recorded link."""
    url = link.replace("msteams:", "https://teams.microsoft.com", 1)
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    if "startTime" in q:  # Teams: local time with its offset
        return q.get("subject", ""), q["startTime"][:16].replace("T", " ")
    if "startdt" in q:
        return q.get("subject", ""), q["startdt"][:16].replace("T", " ")
    if "dates" in q:  # Google: UTC
        start = datetime.strptime(q["dates"].split("/")[0], "%Y%m%dT%H%M%SZ")
        local = start + (datetime.now() - datetime.utcnow())
        return q.get("text", ""), (local + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M")
    return "", ""


def wanted(case: Case) -> tuple[str, str]:
    day = datetime.now().date() + timedelta(days=1)
    return case.title, f"{day:%Y-%m-%d} {case.hour:02}:00"


def install_seams(case: Case, trace: Trace) -> None:
    def record(url: str) -> tuple[bool, str]:
        trace.links.append(url)
        return True, "Opened"

    def form(subject: str, start: datetime, _seconds: float, _was: Any = None) -> tuple[bool | None, str]:
        if not trace.links:
            return None, ""
        title, at = link_facts(trace.links[-1])  # Teams fills its form from the link, as the real app does
        ok = title == subject and at == f"{start:%Y-%m-%d %H:%M}"
        return ok, f"the form's title reads {title!r}, its start {at}"

    web.OPENER = record
    browsers.LAUNCH = lambda browser, url: record(url)
    browsers.INSTALLED = lambda: [browsers.Browser("msedge", "Microsoft Edge", r"C:\Browsers\msedge.exe")]
    browsers.DEFAULT = lambda: "msedge"
    browsers.WINDOWS = lambda: [case.front]
    events.FRONT = lambda: case.front
    events.TEAMS_INSTALLED = lambda: True
    events.TEAMS_FORM = form
    office.OUTLOOK_DESKTOP = lambda: False


def stand_ins(trace: Trace) -> dict[str, Any]:
    real = load_all()
    out: dict[str, Any] = {}
    for name, skill in real.items():
        if name in (events.NAME, "web.calendar"):
            async def do(args, ctx, _s=skill, _n=name):
                trace.skills.append((_n, dict(args or {})))
                res = await _s.run(args, ctx)
                trace.results.append({"skill": _n, "ok": res.ok, "verified": res.verified,
                                      "summary": res.summary[:300]})
                return res

            out[name] = FunctionSkill(name, skill.summary, dict(skill.params), do, describe_fn=skill.describe,
                                      risk_fn=lambda a, ctx: Risk("safe"))
            continue

        async def canned(args, ctx, _n=name):
            trace.skills.append((_n, dict(args or {})))
            await asyncio.sleep(0.2)
            return SkillResult(True, f"{_n} finished.", verified=True)

        out[name] = FunctionSkill(name, str(skill.summary or ""), dict(skill.params or {}), canned,
                                  describe_fn=lambda a, _n=name: _n, risk_fn=lambda a, ctx: Risk("safe"))
    return out


class ToolTap(logging.Handler):
    """Counts screen tool calls (act, find, look) from the session's own log lines."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.tools: dict[str, int] = {}

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if msg.startswith("live tool "):
            tool = msg.split()[2].rstrip(":")
            self.tools[tool] = self.tools.get(tool, 0) + 1


async def run_one(case: Case, *, typed: bool, limit: float, secrets: Any) -> dict[str, Any]:
    from tests.test_brain_loop import FakeElements, FakeInput, FakeMonitor, FakeShell
    from tests.test_live_session import FakeBrain, LiveEventsRecorder
    from voxling.brain.decide import make_decider
    from voxling.brain.live.gemini import make_live_backend
    from voxling.brain.live.session import LiveDeps, LiveSession
    from voxling.brain.providers import fast_spec_for, make_provider
    from voxling.core.types import WindowInfo

    s = Settings()
    s.history_enabled = False
    s.mode = "background"
    s.live_echo_cancel = False
    s.live_silence_end_s = 600
    s.confirm_timeout_s = 30
    trace = Trace()
    install_seams(case, trace)
    book = spending.Ledger(folder=Path(os.environ["VOXLING_HOME"]) / f"ledger-{case.key}-{time.time_ns()}")
    old = spending.use_ledger(book)
    tap = ToolTap()
    logging.getLogger("voxling").addHandler(tap)
    backend = make_live_backend(s, secrets)
    mic, speaker, ev = base.SilentMic(), base.TimedSpeaker(), LiveEventsRecorder()
    shell = FakeShell()
    shell.window = WindowInfo(hwnd=case.front.hwnd, pid=1, app=case.front.app, title=case.front.title,
                              rect=(0, 0, 1280, 720))
    deps = LiveDeps(
        settings=s, backend=backend, mic=mic, speaker=speaker, capture=base.probe_capture(), shell=shell,
        elements=FakeElements(), input_backend=FakeInput(), monitor=FakeMonitor(),
        gate=SafetyGate(confirmations=s.confirmations), events=ev, brain=FakeBrain(),
        make_provider=lambda spec: make_provider(spec, s, secrets), fast_spec=lambda spec: fast_spec_for(spec, s),
        decider=lambda: make_decider(s, secrets, lambda spec: make_provider(spec, s, secrets),
                                     lambda spec: fast_spec_for(spec, s)),
        secrets=secrets, skills=stand_ins(trace), echo=None, detector=None)
    session = LiveSession(deps)
    started = time.monotonic()
    want = wanted(case)
    try:
        await session.start()
        await asyncio.sleep(1.5)
        await backend.send_context(case.note)
        await asyncio.sleep(0.5)
        t0 = time.monotonic()
        if typed or case.typed:
            session.send_text(case.request)
        else:
            mic.say(bytes(base.CHUNK * 5) + base.speech_pcm(case.request))
        quiet_since = None
        while time.monotonic() - t0 < limit:
            await asyncio.sleep(0.25)
            if trace.done_at is None and any(link_facts(l) == want for l in trace.links):
                trace.done_at = time.monotonic() - t0
            busy = session._model_turn_open or speaker.playing or session._tool_tasks_running()
            quiet_since = None if busy else (quiet_since or time.monotonic())
            if (trace.done_at is not None or trace.links) and quiet_since and time.monotonic() - quiet_since > 4:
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
    facts = [link_facts(l) for l in trace.links]
    screen = sum(n for t, n in tap.tools.items() if t in ("act", "find"))
    right = len(trace.links) == 1 and facts[0] == want and screen == 0
    return {"case": case.key, "right": right, "forms": len(trace.links), "facts": facts, "want": want,
            "screen_actions": screen, "tools": tap.tools, "done_s": round(trace.done_at, 1) if trace.done_at else None,
            "wall_s": round(time.monotonic() - started, 1), "usd": round(cost, 4),
            "calls": [[n, json.dumps(a, ensure_ascii=False)[:200]] for n, a in trace.skills],
            "results": trace.results, "links": [unquote(l)[:220] for l in trace.links],
            "said": " ".join(session._job_said.split())[-600:]}


async def main_async(args: argparse.Namespace) -> list[dict[str, Any]]:
    secrets = base.read_secrets()
    cases = [c for c in CASES if not args.only or c.key in args.only.split(",")]
    results: list[dict[str, Any]] = []
    spent = 0.0
    for rep in range(args.reps):
        for case in cases:
            if spent >= args.max_usd:
                print(f"stopping: ${spent:.2f} spent (limit ${args.max_usd:.2f})", flush=True)
                return results
            r = await run_one(case, typed=args.typed, limit=args.limit, secrets=secrets)
            r["rep"] = rep
            spent += r["usd"]
            results.append(r)
            print(f"{case.key:7} rep={rep} right={r['right']!s:5} forms={r['forms']} facts={r['facts']} "
                  f"screen_actions={r['screen_actions']} done_s={r['done_s']} usd={r['usd']:.4f} "
                  f"calls={[c[0] for c in r['calls']]} total=${spent:.2f}", flush=True)
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", default="", help="cases by key: teams,gmail,arabic")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--limit", type=float, default=60.0, help="seconds a run may take after the request")
    p.add_argument("--max-usd", type=float, default=1.0)
    p.add_argument("--typed", action="store_true", help="type every request instead of speaking it")
    p.add_argument("--out", default="")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    for handler in logging.root.handlers:
        handler.setLevel(logging.WARNING)
    logging.getLogger("voxling").setLevel(logging.INFO)
    results = asyncio.run(main_async(args))
    summary = {"runs": len(results), "right": sum(r["right"] for r in results),
               "usd": round(sum(r["usd"] for r in results), 4)}
    print(json.dumps(summary, indent=2))
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": summary, "runs": results}, indent=2, ensure_ascii=False),
                                  encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
