"""What a live conversation costs: a fixed set of typed requests through a real ``gemini-4-live`` session.

    python scripts/live_cost_bench.py                 # all requests, frames on
    python scripts/live_cost_bench.py --only 2,3 --no-frames --max-usd 0.5
    python scripts/live_cost_bench.py --out bench.json --label before
    python scripts/live_cost_bench.py --src ../base/src     # another copy of Voxling (a checkout of an older commit)
    python scripts/live_cost_bench.py --sizes                # only the instruction and tool sizes (free)

It builds the system instruction and the tool declarations the way ``LiveSession.start`` does (background
mode, English, memory off, camera off, every registered skill), opens a real connection with
``GeminiLiveBackend`` and types each request. Tools and skills never run: every call gets a canned result
(``fake_result``), so nothing on this PC is touched: no files, microphone, screen, browser or settings. The
"screen" is a synthetic picture that changes after each action; frames go out at the session's pace
(one a second while a request is busy, only when the picture changed).

The Gemini key is read the way the app reads it (Windows Credential Manager) and is never printed.

For each request it reports the generations (one per model reply: the first, and one after each tool
result), Google's own token counts, and the cost two ways:
- ``meter``: what Voxling's meter books (``usage_from``),
- ``billed``: the per-modality details at their prices, the same formula whatever version runs. This is what
  Google bills: checked against AI Studio's bill for 18-20 Dec 2026 (within 8% a day),
- ``counted``: ``promptTokenCount`` priced in full, for reference only. On gemini-4-live it is about twice the
  details (the instruction and the tools are counted again) and about twice the bill.
It also checks accuracy: the skill (or tool) each request should use, and that the request finished.
"gens" counts tool results plus one, so calls the model makes side by side in one reply count once each.
A typed request is billed about $0.01-0.05 with gemini-4-live; ``--max-usd`` stops starting new ones past a limit.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# --src DIR measures another copy of Voxling (for example a checkout of the commit before a change).
SRC = Path(sys.argv[sys.argv.index("--src") + 1]) if "--src" in sys.argv[:-1] else ROOT / "src"
sys.path.insert(0, str(SRC))

from voxling.brain.live import base as live_base  # noqa: E402
from voxling.brain.live.gemini import GeminiLiveBackend, usage_from  # noqa: E402
from voxling.brain.live.prompt import system_instruction  # noqa: E402
from voxling.brain.live.tools import tool_specs  # noqa: E402
from voxling.brain.live.workflow_tool import INSTRUCTION as WORKFLOW_INSTRUCTION, workflow_spec  # noqa: E402

REQUESTS_PER_HOUR = 80  # measured in the user's own conversations (Dec 2026 log): requests an hour
EXCEL_NOTE = ('[Voxling] In front: excel, window "Sales.xlsx". Controls: e1 field "Name Box"; e2 button "Sort & '
              'Filter"; e3 tab "Home"; e4 tab "Data"; e5 table "Sheet1" (A1:C12, header Name, Region, Amount). '
              "Use these refs directly in act (click @e7); they stay valid while this window stays.")
DESKTOP_NOTE = ('[Voxling] In front: explorer, window "Desktop". Controls: e1 button "Start"; e2 field "Search"; '
                'e3 list "Desktop items". Use these refs directly in act (click @e7); they stay valid while this '
                "window stays.")


@dataclass
class Case:
    text: str
    expect: tuple[str, ...]  # any of these skills (or tools, as "tool:name") means the right pick; () no tool
    note: str = ""  # a screen summary sent (as context) before the request
    args_has: tuple[str, ...] = ()  # argument names the expected skill call should carry
    app: str = ""  # the app the note is about: its rules ride along, as LiveTools.watch_screen sends them
    said_has: tuple[str, ...] = ()  # the answer must contain one of these (case does not matter)


CASES: list[Case] = [
    Case("What's the capital of Australia? Just tell me.", ()),
    Case("Make a three-slide PowerPoint about healthy breakfasts.", ("office.ppt_new",), args_has=("slides",)),
    Case("Make that deck orange and black.", ("office.ppt_update",), args_has=("theme",)),
    Case("How many PDF files are in my Downloads folder?", ("files.find",), args_has=("count",)),
    Case("Open bbc.com and wikipedia.org in new tabs.", ("web.open",), args_has=("urls",)),
    Case("Draw a house with a tree next to it in Paint.", ("draw.picture",), args_has=("shapes",)),
    Case("Sort this sheet by the second column.", ("office.excel_sort",), note=EXCEL_NOTE, args_has=("column",),
         app="excel"),
    Case("Install VLC.", ("apps.install",)),
    Case("Write a Gmail draft to sam@example.com saying the breakfast deck is ready, with the deck attached.",
         ("web.mail_draft", "web.mail_with_files"), args_has=("attachments",)),
    Case("Put a meeting with Dana in my Google Calendar tomorrow at 10.", ("web.calendar",), args_has=("start",)),
    # A long one: four big reads push the context past the trim; the model must still know what it was asked.
    Case("Read the four text files report1.txt, report2.txt, report3.txt and report4.txt on my Desktop with "
         "files.read, one after the other, then tell me which one mentions the code word ZEBRA.",
         ("files.read", "files.find_and_read"), said_has=("report3", "report 3", "third", "three")),
]

LONG_TEXT = " ".join(f"Line {i}: quarterly figures for region {i % 9} rose by {i % 13} percent against plan."
                     for i in range(420))  # about 6,000 tokens


def read_text(args: dict[str, Any]) -> dict[str, Any]:
    path = str(args.get("path") or args.get("name") or "")
    text = LONG_TEXT
    if "3" in path:
        text = text[: len(text) // 2] + " Note: the code word is ZEBRA. " + text[len(text) // 2:]
    return {"path": path or "report.txt", "text": text}


# --------------------------------------------------------------------------- fakes


class FakeScreen:
    """A synthetic picture that changes after each action (no real screen is read)."""

    def __init__(self) -> None:
        self.version = 0
        self.sent = -1

    def changed(self) -> None:
        self.version += 1

    def jpeg(self) -> bytes:
        from PIL import Image, ImageDraw

        img = Image.new("RGB", (1280, 720), (240, 240, 240))
        draw = ImageDraw.Draw(img)
        for i in range(12):
            draw.text((40, 40 + i * 50), f"Row {i + 1}: item {(i * 7 + self.version) % 31} of the fake window",
                      fill=(20, 20, 20))
        draw.rectangle((900, 100 + (self.version * 37) % 400, 1200, 160 + (self.version * 37) % 400),
                       fill=(60, 120, 200))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        return buf.getvalue()


SKILL_DATA: dict[str, dict[str, Any]] = {
    "office.ppt_new": {"presentation": "Presentation1", "slides": 3},
    "office.ppt_update": {"presentation": "Presentation1", "changed": ["theme"]},
    "files.find": {"total": 12, "matches": [{"path": "C:\\Users\\Test\\Downloads\\report.pdf"}], "complete": True},
    "web.open": {"opened": 2, "tabs": ["BBC", "Wikipedia"]},
    "draw.picture": {"drawn": True, "window": "Untitled - Paint"},
    "office.excel_sort": {"sorted_by": "Region", "rows": 11},
    "apps.install": {"installed": "VideoLAN.VLC", "version": "3.0.21"},
    "web.mail_draft": {"draft": "open", "attached": ["Presentation1.pptx"]},
    "web.mail_with_files": {"draft": "open", "attached": ["Presentation1.pptx"]},
    "web.calendar": {"opened": True, "date": "tomorrow", "start": "10:00", "saved": False},
}


def fake_result(name: str, args: dict[str, Any], screen: FakeScreen) -> dict[str, Any]:
    """A plausible result for one tool call. Nothing really runs."""
    if name == "skill":
        skill = str(args.get("name") or "")
        screen.changed()
        data = read_text(args.get("args") or {}) if skill in ("files.read", "files.find_and_read") else \
            SKILL_DATA.get(skill, {"result": "ok"})
        out = {"ok": True, "skill": skill, "status": "done", "summary": f"{skill} finished.", "data": data,
               "verified": True, "seen": "the change is on the screen"}
        try:
            from voxling.brain.live import topics
        except ImportError:
            return out
        return topics.with_rules(out, RULES_SENT)  # as LiveTools.call does
    if name == "act":
        screen.changed()
        lines = str(args.get("lines") or args.get("text") or "").splitlines() or ["(step)"]
        return {"ok": True, "ran": lines, "not_run": [],
                "controls": 'e1 button "OK"; e2 field "Search"; e3 list "Items"'}
    if name == "look":
        return {"ok": True, "window": "the window in front",
                "controls": ['e1 button "OK"', 'e2 field "Search"', 'e3 list "Items"', 'e4 text "Row 1"']}
    if name == "find":
        return {"ok": True, "ref": "e3", "name": "Items"}
    if name == "check":
        return {"answer": "yes", "reason": "the screen shows it"}
    if name == "confirm":
        screen.changed()
        return {"ok": True, "status": "done", "verified": True}
    rules = _rules_result(name, args)
    if rules is not None:
        return rules
    return {"ok": True}


RULES_SENT: set[str] = set()


def _rules_result(name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """The real answer of the rules lookup (it only returns text), when this version of Voxling has it."""
    try:
        from voxling.brain.live import topics
    except ImportError:
        return None
    return topics.rules_result(args, RULES_SENT) if name == topics.RULES_TOOL else None


# --------------------------------------------------------------------------- the instruction


SKILL_NAMES: set[str] = set()


def build() -> tuple[str, list[Any]]:
    """The instruction and tools as ``LiveSession.start`` builds them (background mode, English, memory off)."""
    from voxling.skills.base import load_all
    from voxling.skills.runner import catalogue

    registry = load_all()
    names = sorted(registry)
    SKILL_NAMES.update(names)
    instruction = system_instruction("background", "en", catalogue(registry), "match", web_search=True,
                                     fallback="", talk="little", subscriber=False)
    instruction += ("\nThe camera is off in Settings: you have no camera tool. If the user asks you to "
                    "look through the camera, tell them they can turn on \"Let Voxling look through the "
                    "camera\" in Settings > Privacy.")
    instruction += ("\nPreference notes are handled locally by Voxling. For 'remember that ...', "
                    "'show my preferences' or 'search my history for ...', let the user check the "
                    "local notice. Do not write a file, search the web, or claim a preference was saved.")
    instruction += WORKFLOW_INSTRUCTION
    specs = list(tool_specs(names, recall=False, remember=False, camera=False, share=True)) + [workflow_spec()]
    return instruction, specs


# --------------------------------------------------------------------------- one run


@dataclass
class Gen:
    prompt: int = 0
    listed: int = 0
    out: int = 0
    meter_usd: float = 0.0
    billed_usd: float = 0.0
    counted_usd: float = 0.0
    image: int = 0


@dataclass
class Result:
    text: str
    gens: int = 0  # model replies: the first, and one after each tool result
    turns: int = 0  # usage reports (Google sends one per finished turn)
    prompt: int = 0
    listed: int = 0
    out: int = 0
    image: int = 0
    frames: int = 0
    meter_usd: float = 0.0
    billed_usd: float = 0.0
    counted_usd: float = 0.0
    tools: list[str] = field(default_factory=list)
    skills: list[tuple[str, dict]] = field(default_factory=list)
    picked: bool = False
    args_ok: bool = False
    finished: bool = False
    seconds: float = 0.0
    said: str = ""
    calls: list[str] = field(default_factory=list)
    raw: list[dict] = field(default_factory=list)


def costs(meta: dict[str, Any]) -> tuple[float, float, float, int, int]:
    """(meter, billed, counted usd, promptTokenCount, listed prompt tokens) for one usageMetadata.

    ``billed`` and ``counted`` are the same formulas whatever version of Voxling runs. ``billed``: the listed
    parts at their prices, the response's listed parts and the thoughts too. ``counted`` adds the rest of
    ``promptTokenCount`` and of ``responseTokenCount`` at the text prices. ``meter`` is what this version's
    ``usage_from`` books."""
    p = live_base
    rows = meta.get("promptTokensDetails") or []
    by = {"AUDIO": 0, "IMAGE": 0, "TEXT": 0}
    for row in rows:
        m = str(row.get("modality", "")).upper()
        by["AUDIO" if m == "AUDIO" else "IMAGE" if m in ("IMAGE", "VIDEO") else "TEXT"] += int(row.get("tokenCount") or 0)
    listed = sum(by.values())
    prompt = int(meta.get("promptTokenCount") or 0)
    out_rows = meta.get("responseTokensDetails") or []
    out_audio = sum(int(r.get("tokenCount") or 0) for r in out_rows if str(r.get("modality", "")).upper() == "AUDIO")
    out_text = sum(int(r.get("tokenCount") or 0) for r in out_rows) - out_audio
    thoughts = int(meta.get("thoughtsTokenCount") or 0)
    billed = (by["TEXT"] * p.PRICE_IN_TEXT + by["AUDIO"] * p.PRICE_IN_AUDIO + by["IMAGE"] * p.PRICE_IN_IMAGE
              + out_audio * p.PRICE_OUT_AUDIO + (out_text + thoughts) * p.PRICE_OUT_TEXT) / 1_000_000
    out_rest = max(0, int(meta.get("responseTokenCount") or 0) - out_audio - out_text)
    counted = billed + (max(0, prompt - listed) * p.PRICE_IN_TEXT + out_rest * p.PRICE_OUT_TEXT) / 1_000_000
    return usage_from(meta).cost_usd(), billed, counted, prompt, listed


class BenchBackend(GeminiLiveBackend):
    """Keeps Google's raw usageMetadata (the meter may not book all of it)."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.raw_usage: list[dict[str, Any]] = []

    def _handle_message(self, msg: Any) -> bool:
        meta = msg.get("usageMetadata") if isinstance(msg, dict) else None
        if isinstance(meta, dict):
            self.raw_usage.append(meta)
        return super()._handle_message(msg)


def read_key() -> str:
    from voxling.brain.providers.base import read_key as _read
    from voxling.win.credentials import CredentialStore

    return _read(CredentialStore(), "gemini")


async def run_case(b: BenchBackend, events: Any, case: Case, screen: FakeScreen, *, frames: bool,
                   quiet_s: float = 2.5, limit_s: float = 90.0) -> Result:
    res = Result(case.text)
    if case.note:
        note = case.note
        try:
            from voxling.brain.live import topics

            note += topics.app_rules(case.app, RULES_SENT)[1]
            RULES_SENT.update({topics.APP_TOPICS.get(case.app, "")} - {""})
        except (ImportError, AttributeError):
            pass
        await b.send_context(note)
        await asyncio.sleep(0.3)
    used_before = len(b.raw_usage)
    t0 = time.monotonic()
    await b.send_text(case.text)
    res.gens = 1
    pending = 0
    done_at: float | None = None
    last_frame = 0.0
    while True:
        now = time.monotonic()
        if now - t0 > limit_s:
            break
        if done_at is not None and pending == 0 and now - done_at > quiet_s:
            res.finished = True
            break
        if frames and pending == 0 and done_at is None and now - last_frame >= 1.0 and screen.sent != screen.version:
            await b.send_frame(screen.jpeg())  # the session's pace: one a second while busy, only on change
            screen.sent = screen.version
            res.frames += 1
            last_frame = now
        try:
            ev = await asyncio.wait_for(events.get(), 0.25)
        except (TimeoutError, asyncio.TimeoutError):
            continue
        if ev.kind == "tool_call":
            done_at = None
            res.tools.append(ev.name)
            if ev.name in SKILL_NAMES:  # a skill called by its own name: the app runs it as that skill
                res.skills.append((ev.name, dict(ev.args)))
                result = fake_result("skill", {"name": ev.name, "args": dict(ev.args)}, screen)
                res.gens += 1
                await b.send_tool_result(ev.call_id, ev.name, result)
                continue
            res.calls.append(f"{ev.name}({json.dumps(ev.args, ensure_ascii=False)[:120]})")
            if ev.name == "skill":  # as LiveTools.skill reads them: fields beside name, or args as text or an object
                extra = {k: v for k, v in ev.args.items() if k not in ("name", "args")}
                raw = extra or ev.args.get("args") or {}
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw or "{}")
                    except ValueError:
                        raw = {}
                res.skills.append((str(ev.args.get("name") or ""), raw if isinstance(raw, dict) else {}))
            result = fake_result(ev.name, {**ev.args, "args": res.skills[-1][1]} if ev.name == "skill" and res.skills
                                 else ev.args, screen)
            res.gens += 1
            await b.send_tool_result(ev.call_id, ev.name, result)
        elif ev.kind == "turn_complete":
            done_at = time.monotonic()
        elif ev.kind == "transcript_out" and ev.text:
            res.said += ev.text
            if done_at is not None:
                done_at = time.monotonic()
        elif ev.kind in ("transcript_in", "audio", "usage", "activity"):
            if ev.kind in ("audio", "transcript_out") and done_at is not None:
                done_at = time.monotonic()  # still talking
        elif ev.kind in ("error", "closed"):
            break
    res.seconds = time.monotonic() - t0
    res.raw = b.raw_usage[used_before:]
    for meta in b.raw_usage[used_before:]:
        meter, billed, counted, prompt, listed = costs(meta)
        res.turns += 1
        res.meter_usd += meter
        res.billed_usd += billed
        res.counted_usd += counted
        res.prompt += prompt
        res.listed += listed
        res.out += int(meta.get("responseTokenCount") or 0) + int(meta.get("thoughtsTokenCount") or 0)
        res.image += sum(int(r.get("tokenCount") or 0) for r in meta.get("promptTokensDetails") or []
                         if str(r.get("modality", "")).upper() in ("IMAGE", "VIDEO"))
    picked_names = {n for n, _ in res.skills} | {f"tool:{t}" for t in res.tools}
    if case.expect:
        res.picked = bool(picked_names & set(case.expect))
        hits = [a for n, a in res.skills if n in case.expect]
        res.args_ok = res.picked and all(any(k in a for a in hits) for k in case.args_has)
    else:
        res.picked = not res.tools
        res.args_ok = res.picked
    if case.said_has:
        res.args_ok = res.args_ok and any(w.lower() in res.said.lower() for w in case.said_has)
    return res


async def bench(cases: list[Case], *, frames: bool, max_usd: float) -> dict[str, Any]:
    key = read_key()
    if not key:
        raise SystemExit("No Gemini key is saved in Windows Credential Manager.")
    instruction, specs = build()
    b = BenchBackend(api_key=key, language="en")
    await b.connect(instruction, specs)
    events: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:  # a cancelled wait must not end the backend's event stream
        async for ev in b.events():
            await events.put(ev)

    pumping = asyncio.create_task(pump())
    screen = FakeScreen()
    await b.send_context(DESKTOP_NOTE)
    results: list[Result] = []
    spent = 0.0
    try:
        for i, case in enumerate(cases, 1):
            if spent >= max_usd:
                print(f"stopping: {spent:.3f} USD spent, the limit is {max_usd:.2f}")
                break
            r = await run_case(b, events, case, screen, frames=frames)
            spent += r.billed_usd
            results.append(r)
            skills = ", ".join(n for n, _ in r.skills) or "-"
            print(f"{i:2} gens={r.gens:2} turns={r.turns} prompt={r.prompt:7} listed={r.listed:7} img={r.image:5} "
                  f"frames={r.frames:2} meter=${r.meter_usd:.4f} billed=${r.billed_usd:.4f} "
                  f"pick={'ok' if r.picked else 'MISS'} args={'ok' if r.args_ok else 'MISS'} "
                  f"done={'yes' if r.finished else 'NO'} {r.seconds:4.1f}s tools={','.join(r.tools) or '-'} "
                  f"skills={skills} said={' '.join(r.said.split())[:160]!r}", flush=True)
    finally:
        await b.close()
        pumping.cancel()
    n = len(results) or 1
    gens = sum(r.gens for r in results)
    summary = {
        "instruction_bytes": len(instruction.encode("utf-8")),
        "tool_bytes": len(json.dumps([{"name": t.name, "description": t.description, "parameters": t.parameters}
                                      for t in specs], ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
        "requests": len(results),
        "generations": gens,
        "turns": sum(r.turns for r in results),
        "frames": sum(r.frames for r in results),
        "avg_prompt_per_gen": round(sum(r.prompt for r in results) / max(1, gens)),
        "avg_listed_per_gen": round(sum(r.listed for r in results) / max(1, gens)),
        "image_tokens": sum(r.image for r in results),
        "meter_usd": round(sum(r.meter_usd for r in results), 4),
        "billed_usd": round(sum(r.billed_usd for r in results), 4),
        "counted_usd": round(sum(r.counted_usd for r in results), 4),
        "billed_usd_per_request": round(sum(r.billed_usd for r in results) / n, 5),
        "billed_usd_per_hour": round(sum(r.billed_usd for r in results) / n * REQUESTS_PER_HOUR, 2),
        "picked": sum(r.picked for r in results),
        "args_ok": sum(r.args_ok for r in results),
        "finished": sum(r.finished for r in results),
        "cases": [r.__dict__ for r in results],
    }
    return summary


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--only", default="", help="request numbers, e.g. 2,3")
    p.add_argument("--no-frames", action="store_true")
    p.add_argument("--max-usd", type=float, default=1.5, help="stop starting requests past this spend")
    p.add_argument("--out", default="", help="write the results here as JSON")
    p.add_argument("--label", default="")
    p.add_argument("--sizes", action="store_true", help="only print the instruction and tool sizes (free)")
    p.add_argument("--src", default="", help="the src folder of the Voxling to measure (default: this one)")
    p.add_argument("--trim", default="", help="trigger,target tokens of the context trim, e.g. 40000,20000")
    args = p.parse_args(argv)
    if args.trim:
        from voxling.brain.live import gemini

        gemini.CONTEXT_TRIGGER_TOKENS, gemini.CONTEXT_TARGET_TOKENS = (int(x) for x in args.trim.split(","))
    if args.sizes:
        instruction, specs = build()
        tool_bytes = len(json.dumps([{"name": t.name, "description": t.description, "parameters": t.parameters}
                                     for t in specs], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        print(f"instruction {len(instruction.encode('utf-8'))} bytes, tools {len(specs)} ({tool_bytes} bytes)")
        return 0
    picked = [int(x) for x in args.only.split(",") if x.strip()] if args.only else list(range(1, len(CASES) + 1))
    cases = [CASES[i - 1] for i in picked]
    summary = asyncio.run(bench(cases, frames=not args.no_frames, max_usd=args.max_usd))
    summary["label"] = args.label
    print(json.dumps({k: v for k, v in summary.items() if k != "cases"}, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    raise SystemExit(main())
