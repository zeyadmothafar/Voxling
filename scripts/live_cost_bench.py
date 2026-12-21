"""What a live conversation costs: a fixed set of typed requests through a real ``gemini-4-live`` session.

    python scripts/live_cost_bench.py                 # all requests, frames on
    python scripts/live_cost_bench.py --only 2,3 --no-frames --max-usd 0.5
    python scripts/live_cost_bench.py --out bench.json --label before
    python scripts/live_cost_bench.py --src ../base/src     # another copy of Voxling (a checkout of an older commit)
    python scripts/live_cost_bench.py --sizes                # only the instruction and tool sizes (free)
    python scripts/live_cost_bench.py --chains               # six long chains (CHAINS) instead of CASES; --all: both
    python scripts/live_cost_bench.py --voice                # each request spoken (Windows' own voice), not typed
    python scripts/live_cost_bench.py --all --lean --worker gemini-3.5-flash-lite   # lean live + the job worker
    python scripts/live_cost_bench.py --chains --act-lists   # act lists what is on screen after a scroll (lever 2)
    python scripts/live_cost_bench.py --thinking minimal     # the live model's thinking level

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
It also checks accuracy: the skill (or tool) each request should use, every part of a chain (``needs``), the
answer (``said_has``), and that the request finished. When the model stops before that, the bench sends the
session's own "not finished yet" reminder (``--remind``, 2 by default), as the app does. Chains run against a
small fake world (``NavWorld``): a list read two items at a time by scrolling, an inbox whose mails open on a click.
With ``--worker MODEL`` a job handed to task runs on the real job worker (``brain/live/job_worker.py``) against
the same fakes, and its model calls are added (``worker_usd``).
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
    needs: tuple[tuple[str, ...], ...] = ()  # each group: one of these skills must be used (a chain's parts)
    world: str = ""  # a NavWorld for act/look/find (see WORLDS)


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

STOCK_NOTE = ('[Voxling] In front: stockview, window "Laptops - Stock Viewer". Controls: e1 field "Filter"; e4 '
              'button "Sort by"; e5 list "Items". Use these refs directly in act (click @e7); they stay valid while '
              "this window stays.")
OUTLOOK_NOTE = ('[Voxling] In front: outlook, window "Inbox - Outlook". Controls: e1 field "Search"; e2 button "New '
                'email"; e5 list item "Quarterly numbers, 9:12"; e6 list item "Lunch on Friday?, 8:40"; e7 list item '
                '"Invoice 2291, Yesterday". Use these refs directly in act (click @e7); they stay valid while this '
                "window stays.")

# Long chains, the kind real conversations have (log of 18-21 Dec 2026: 8% of requests had 6 to 39 steps and made
# about half of all tool results; most were act/look loops on a page, the rest several skills in a row).
CHAINS: list[Case] = [
    Case("Find the newest PDF in my Downloads folder, read it, and write a short summary of it into a new Word "
         "document on my Desktop.", ("files.find", "files.find_and_read", "files.read", "office.word_new"),
         needs=(("files.find", "files.find_and_read", "files.read"), ("office.word_new", "files.write"))),
    Case("Sort this sheet by Amount, add a total row under it, then make a bar chart of the amounts by name.",
         ("office.excel_sort",), note=EXCEL_NOTE, app="excel",
         needs=(("office.excel_sort",), ("office.excel_total_row",), ("office.excel_chart",))),
    Case("Search the web for the three best-rated budget laptops this year and put them in a table in a new Word "
         "document.", ("web.search", "office.word_new"), needs=(("web.search", "web.read"), ("office.word_new",))),
    Case("Read report.docx on my Desktop, make a five-slide deck from it, and put the deck in a Gmail draft to "
         "dana@example.com.", ("office.word_read", "files.read", "office.ppt_new"),
         needs=(("office.word_read", "files.read", "files.find_and_read"), ("office.ppt_new",),
                ("web.mail_with_files", "web.mail_draft", "web.mail_attach"))),
    Case("Scroll through this list and tell me the name and price of the cheapest laptop in it.",
         ("tool:act", "tool:look"), note=STOCK_NOTE, app="stockview", world="shop",
         said_has=("279",)),
    Case("Open the three emails at the top of my inbox one by one and tell me who sent each.",
         ("tool:act", "office.outlook_read"), note=OUTLOOK_NOTE, app="outlook", world="mail",
         said_has=("Priya",)),
]

SHOP_ITEMS = [("HP 15 Laptop", "$449"), ("Acer Aspire 3", "$329"), ("ASUS Vivobook Go", "$389"),
              ("Dell Inspiron 15", "$499"), ("Lenovo IdeaPad 1", "$279"), ("Samsung Galaxy Book4", "$549"),
              ("MSI Modern 14", "$399"), ("Microsoft Surface Laptop Go", "$599")]
MAILS = {"e5": ("Quarterly numbers", "Priya Shah"), "e6": ("Lunch on Friday?", "Tom Becker"),
         "e7": ("Invoice 2291", "Billing at Contoso")}


class NavWorld:
    """A window that answers act, look and find: a shop page read two items at a time by scrolling, or an inbox
    whose emails open on a click. act lists the controls only when another window comes to the front, as
    ``LiveTools._outcome`` does; ``act_lists`` (lever 2) makes it list what changed after a scroll too."""

    act_lists = False

    def __init__(self, kind: str) -> None:
        self.kind, self.pos, self.open = kind, 0, ""

    def controls(self) -> list[str]:
        if self.kind == "shop":
            rows = SHOP_ITEMS[self.pos * 2:self.pos * 2 + 2]
            out = ['e1 field "Filter"', 'e4 button "Sort by"']
            for i, (name, price) in enumerate(rows):
                out += [f'e{10 + self.pos * 4 + i * 2} link "{name}"', f'e{11 + self.pos * 4 + i * 2} text "{price}"']
            out.append("(end of the list)" if self.pos >= 3 else '(more below: scroll down)')
            return out
        if self.open:
            subject, sender = MAILS[self.open]
            return ['e2 button "Back to Inbox"', f'e20 text "{subject}"', f'e21 text "From: {sender}"',
                    'e22 document "Message body"']
        return [f'{ref} list item "{subj}"' for ref, (subj, _) in MAILS.items()]

    def title(self) -> str:
        if self.kind == "shop":
            return "Laptops - Stock Viewer"
        return f"{MAILS[self.open][0]} - Message" if self.open else "Inbox - Outlook"

    def act(self, args: dict) -> dict:
        raw = args.get("lines") or args.get("text") or ""
        lines = raw if isinstance(raw, list) else str(raw).splitlines()
        before, moved = self.title(), False
        for line in lines:
            low = str(line).lower()
            if "scroll" in low and self.kind == "shop":
                self.pos = max(0, min(3, self.pos + (-1 if "up" in low else 1)))
                moved = True
            for ref in MAILS:
                if f"@{ref}" in low and self.kind == "mail":
                    self.open = ref
            if ("@e2" in low or "back" in low or "escape" in low or "alt+left" in low) and self.kind == "mail":
                self.open = ""
        out: dict[str, Any] = {"ok": True, "results": [f"{line}: done." for line in lines],
                               "screen": f'In front: {self.kind}, window "{self.title()}".'}
        if self.title() != before:
            out["controls"] = "Controls: " + "; ".join(self.controls()) + "."
        elif moved and self.act_lists:
            out["on_screen"] = "\n".join(self.controls())  # as LiveTools._outcome lists it after a scroll
        return out

    def look(self) -> dict:
        return {"screen": f'In front: {self.kind}, window "{self.title()}".', "elements": "\n".join(self.controls())}


WORLDS: dict[str, NavWorld] = {}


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
    "office.word_new": {"document": "Document1", "saved": "C:\\Users\\Test\\Desktop\\Summary.docx"},
    "office.excel_total_row": {"row": 13, "total": 5310.5},
    "office.excel_chart": {"chart": "Chart 1", "kind": "bar", "series": 11},
    "office.word_read": {"path": "C:\\Users\\Test\\Desktop\\report.docx", "text": "Q3 report. Revenue rose 12% "
                         "to 4.1 million. Costs fell 3%. Two new markets: Spain and Poland. Hiring paused. Outlook: "
                         "steady growth in Q4, a new product in January."},
    "web.search": {"results": [{"title": "Best budget laptops 2026", "snippet": "Acer Aspire 3 (4.6 stars, $329), "
                   "Lenovo IdeaPad 1 (4.5, $279), ASUS Vivobook Go (4.4, $389)"}]},
    "web.mail_attach": {"draft": "open", "attached": ["Presentation1.pptx"]},
    "office.outlook_read": {"error": "No skill reads Outlook messages one by one; use the screen."},
}


def fake_result(name: str, args: dict[str, Any], screen: FakeScreen) -> dict[str, Any]:
    """A plausible result for one tool call. Nothing really runs."""
    if name == "skill":
        skill = str(args.get("name") or "")
        screen.changed()
        data = read_text(args.get("args") or {}) if skill in ("files.read", "files.find_and_read") and \
            "report" in json.dumps(args.get("args") or {}) and "docx" not in json.dumps(args.get("args") or {}) else \
            SKILL_DATA["office.word_read"] if skill in ("files.read", "files.find_and_read") and \
            "docx" in json.dumps(args.get("args") or {}) else \
            {"path": "C:\\Users\\Test\\Downloads\\Statement-Nov.pdf", "text": "Bank statement for November. "
             "Opening balance 2,310.20, closing 1,985.75. Largest payment: rent 1,150.00."} \
            if skill in ("files.read", "files.find_and_read") else \
            SKILL_DATA.get(skill, {"result": "ok"})
        out = {"ok": True, "skill": skill, "status": "done", "summary": f"{skill} finished.", "data": data,
               "verified": True, "seen": "the change is on the screen"}
        try:
            from voxling.brain.live import topics
        except ImportError:
            return out
        return topics.with_rules(out, RULES_SENT)  # as LiveTools.call does
    world = WORLDS.get("now")
    if world is not None and name in ("act", "look", "find"):
        screen.changed()
        if name == "act":
            return world.act(args)
        if name == "look":
            return world.look()
        target = str(args.get("target") or args.get("text") or "").lower()
        hit = next((c for c in world.controls() if target and target.split()[0] in c.lower()), "")
        return {"ok": bool(hit), "ref": hit.split(" ", 1)[0] if hit else "", "found": bool(hit)}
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
REGISTRY: dict[str, Any] = {}
LIVE_TOOLS = {"act", "look", "find", "check", "say", "draw", "confirm", "task", "mode", "private", "skill", "rules",
              "screen_job", "undo", "share", "workflow"}


THINKING = ""  # --thinking LEVEL: the live model's thinking level (minimal, low...); "" the service's default
LEAN = False  # --lean: the live model only talks and hands every job to the worker (needs --worker)


def build(lean: bool = False) -> tuple[str, list[Any]]:
    """The instruction and tools as ``LiveSession.start`` builds them (background mode, English, memory off);
    ``lean``: the lean live model's."""
    from voxling.skills.base import load_all
    from voxling.skills.runner import catalogue

    registry = load_all()
    REGISTRY.update(registry)
    names = sorted(registry)
    SKILL_NAMES.update(names)
    extra = {"lean": True} if lean else {}
    instruction = system_instruction("background", "en", "" if lean else catalogue(registry), "match", web_search=True,
                                     fallback="", talk="little", subscriber=False, **extra)
    instruction += ("\nThe camera is off in Settings: you have no camera tool. If the user asks you to "
                    "look through the camera, tell them they can turn on \"Let Voxling look through the "
                    "camera\" in Settings > Privacy.")
    instruction += ("\nPreference notes are handled locally by Voxling. For 'remember that ...', "
                    "'show my preferences' or 'search my history for ...', let the user check the "
                    "local notice. Do not write a file, search the web, or claim a preference was saved.")
    instruction += WORKFLOW_INSTRUCTION
    specs = list(tool_specs(names, recall=False, remember=False, camera=False, share=True, **extra)) + [workflow_spec()]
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
    worker_usd: float = 0.0  # the job worker's model calls (lever 1), on top of billed_usd
    worker_calls: int = 0
    worker_in: int = 0
    worker_cached: int = 0
    worker_steps: int = 0
    delegated: str = ""  # how a job handed to task ended
    reminders: int = 0  # "not finished yet" reminders sent (the session's UNFINISHED_TEXT)
    first_audio_at: float = 0.0
    last_audio_at: float = 0.0
    first_word_s: float | None = None  # request sent (typed) or speech ended (spoken) -> Voxling's first audio
    total_s: float | None = None  # ... -> its last audio: the whole request, answer included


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


REMIND = 2  # --remind N: "not finished yet" reminders per request, as the session sends (0: none)


def _median(values: list[float | None]) -> float | None:
    got = sorted(v for v in values if v is not None)
    return round(got[len(got) // 2] if len(got) % 2 else (got[len(got) // 2 - 1] + got[len(got) // 2]) / 2, 2) \
        if got else None


def satisfied(case: Case, res: "Result") -> bool:
    """The oracle for reminders: every part of a chain was done, and the answer has what was asked."""
    used = {n for n, _ in res.skills}
    if case.needs and not all(used & set(group) for group in case.needs):
        return False
    if case.said_has and not any(w.lower() in res.said.lower() for w in case.said_has):
        return False
    return True


VOICE = False  # --voice: each request is spoken (Windows' own text-to-speech, 16 kHz), not typed
WORKER: dict[str, Any] = {}  # --worker MODEL: task op delegate runs the job worker (lever 1) on this model


def speech_pcm(text: str) -> bytes:
    """16 kHz mono 16-bit speech of ``text`` from Windows' built-in voice (free, nothing leaves the PC)."""
    import hashlib
    import subprocess
    import tempfile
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


async def speak(b: Any, text: str, marks: dict[str, float] | None = None, lead: int = 12, tail: int = 40) -> None:
    """Send the spoken request at the microphone's pace (40 ms chunks), with silence around it. ``marks`` gets
    "start" and "end": when the speech itself began and ended (the user stops talking)."""
    chunk = 1280
    speech = speech_pcm(text)
    pcm = bytes(chunk * lead) + speech + bytes(chunk * tail)
    for i in range(0, len(pcm), chunk):
        if marks is not None and i == chunk * lead:
            marks["start"] = time.monotonic()
        if marks is not None and i >= chunk * lead + len(speech) and "end" not in marks:
            marks["end"] = time.monotonic()
        await b.send_audio(pcm[i:i + chunk])
        await asyncio.sleep(0.04)


def bench_step(res: "Result", name: str, args: dict[str, Any], screen: FakeScreen) -> dict[str, Any]:
    """One tool call (from the live model or the job worker) answered by the fakes, and noted in ``res``."""
    res.tools.append(name)
    if name in SKILL_NAMES:  # a skill called by its own name: the app runs it as that skill
        res.skills.append((name, dict(args)))
        return fake_result("skill", {"name": name, "args": dict(args)}, screen)
    res.calls.append(f"{name}({json.dumps(args, ensure_ascii=False)[:120]})")
    if name not in LIVE_TOOLS and str(args.get("name") or "") in SKILL_NAMES:
        name = "skill"  # a skill family called as a tool ("office", name and args inside): LiveTools runs the skill
    if name == "skill":  # as LiveTools.skill reads them: fields beside name, or args as text or an object
        extra = {k: v for k, v in args.items() if k not in ("name", "args")}
        raw = extra or args.get("args") or {}
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or "{}")
            except ValueError:
                raw = {}
        res.skills.append((str(args.get("name") or ""), raw if isinstance(raw, dict) else {}))
        return fake_result("skill", {**args, "args": res.skills[-1][1]}, screen)
    return fake_result(name, args, screen)


async def run_job(res: "Result", text: str, screen: FakeScreen, instruction: str, specs: list[Any]) -> str:
    """task op delegate: the job worker (lever 1) does the steps on the fakes; the note the live model gets."""
    if not WORKER:
        res.delegated = "not simulated"
        return "[Voxling] The job failed: the planner is not simulated in this bench."
    from voxling.brain.live import job_worker

    async def step(name: str, args: dict) -> dict:
        res.worker_steps += 1
        return bench_step(res, name, args, screen)

    def book(model: str, usage: Any, usd: float) -> None:
        res.worker_in += usage.input_tokens
        res.worker_cached += usage.cached_tokens

    model = WORKER.get("model_obj")  # one for the whole run, as LiveTools keeps one per conversation (its cache)
    if model is None:
        model = WORKER["model_obj"] = job_worker.GeminiWorkerModel(WORKER["key"], WORKER["model"])
    worker = job_worker.JobWorker(model, system=instruction, tools=specs, step=step, book=book, skills=REGISTRY)
    out = await worker.run(text, WORKER.get("background", ""))
    res.worker_usd += out.usd
    res.worker_calls += out.calls
    res.delegated = out.state
    note = getattr(job_worker, "job_note", None)
    return note(out) if note else f"[Voxling] The job ended ({out.state}): {out.summary}"


async def run_case(b: BenchBackend, events: Any, case: Case, screen: FakeScreen, *, frames: bool,
                   quiet_s: float = 2.5, limit_s: float = 150.0, instruction: str = "",
                   specs: list[Any] | None = None) -> Result:
    res = Result(case.text)
    WORLDS.clear()
    if case.world:
        WORLDS["now"] = NavWorld(case.world)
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
    marks: dict[str, float] = {}
    speaking: asyncio.Task | None = None
    if VOICE:
        speaking = asyncio.create_task(speak(b, case.text, marks))  # timings count from the end of the speech
    else:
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
            if REMIND and res.reminders < REMIND and not satisfied(case, res):
                # As the session does when the model stops before the request is done (UNFINISHED_TEXT); here an
                # oracle (the case's own checks) stands in for the session's decision model.
                said, did = bool(res.said.strip()), bool(res.tools)
                missing = "You said what you would do next but did not call the tool. " if said and not did else ""
                await b.send_text(f"(Voxling: the user's request is not finished yet: \"{case.text[:300]}\". "
                                  f"{missing}Continue only the missing steps. Never repeat completed actions or open "
                                  "another draft.)")
                res.reminders += 1
                res.gens += 1
                done_at = None
                continue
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
            args = dict(ev.args) if isinstance(ev.args, dict) else {}
            if ev.name == "task" and args.get("op") == "delegate":
                res.tools.append("task")
                quiet = bool(WORKER.get("quiet_start"))
                await b.send_tool_result(ev.call_id, ev.name, {"started": True}, quiet=quiet)
                res.gens += 0 if quiet else 1
                note = await run_job(res, str(args.get("text") or case.text), screen, instruction, specs or [])
                res.gens += 1
                await b.send_text(note)
                continue
            result = bench_step(res, ev.name, args, screen)
            res.gens += 1
            await b.send_tool_result(ev.call_id, ev.name, result)
        elif ev.kind == "turn_complete":
            done_at = time.monotonic()
        elif ev.kind == "transcript_out" and ev.text:
            res.said += ev.text
            if done_at is not None:
                done_at = time.monotonic()
        elif ev.kind in ("transcript_in", "audio", "usage", "activity"):
            if ev.kind == "audio":
                at = getattr(ev, "at", time.monotonic())
                res.first_audio_at = res.first_audio_at or at
                res.last_audio_at = at
            if ev.kind in ("audio", "transcript_out") and done_at is not None:
                done_at = time.monotonic()  # still talking
        elif ev.kind in ("error", "closed"):
            break
    if speaking is not None:
        await speaking
    start = marks.get("end", t0)  # typed: when it was sent; spoken: when the user stopped talking
    res.first_word_s = round(res.first_audio_at - start, 2) if res.first_audio_at else None
    res.total_s = round(res.last_audio_at - start, 2) if res.last_audio_at else None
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
    if case.needs:
        used = {n for n, _ in res.skills}
        res.picked = all(used & set(group) for group in case.needs)
        res.args_ok = res.picked
    if case.said_has:
        if not case.needs and case.world:
            res.picked = res.args_ok = True  # a screen chain: only the answer counts
        res.args_ok = res.args_ok and any(w.lower() in res.said.lower() for w in case.said_has)
    return res


async def bench(cases: list[Case], *, frames: bool, max_usd: float) -> dict[str, Any]:
    key = read_key()
    if not key:
        raise SystemExit("No Gemini key is saved in Windows Credential Manager.")
    instruction, specs = build()  # what the job worker works by (the full live instruction and tools)
    live_instruction, live_specs = build(lean=True) if LEAN else (instruction, specs)
    b = BenchBackend(api_key=key, language="en", **({"thinking_level": THINKING} if THINKING else {}))
    if LEAN:
        from voxling.brain.live.gemini import LEAN_CONTEXT_TOKENS

        b.context_tokens = LEAN_CONTEXT_TOKENS  # as LiveSession.start sets it for a lean conversation
    await b.connect(live_instruction, live_specs)
    events: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:  # a cancelled wait must not end the backend's event stream
        async for ev in b.events():
            ev.at = time.monotonic()  # when it arrived, not when the bench got to it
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
            r = await run_case(b, events, case, screen, frames=frames, instruction=instruction, specs=specs)
            spent += r.billed_usd + r.worker_usd
            results.append(r)
            skills = ", ".join(n for n, _ in r.skills) or "-"
            print(f"{i:2} gens={r.gens:2} turns={r.turns} prompt={r.prompt:7} listed={r.listed:7} img={r.image:5} "
                  f"frames={r.frames:2} meter=${r.meter_usd:.4f} billed=${r.billed_usd:.4f} "
                  f"pick={'ok' if r.picked else 'MISS'} args={'ok' if r.args_ok else 'MISS'} "
                  f"done={'yes' if r.finished else 'NO'} {r.seconds:4.1f}s tools={','.join(r.tools) or '-'} "
                  f"skills={skills} worker=${r.worker_usd:.4f}/{r.worker_calls} calls/{r.worker_cached}c of {r.worker_in} "
                  f"job={r.delegated or '-'} rem={r.reminders} first={r.first_word_s} total={r.total_s} said={' '.join(r.said.split())[:160]!r}", flush=True)
    finally:
        await b.close()
        pumping.cancel()
        if WORKER.get("model_obj") is not None:
            await WORKER.pop("model_obj").aclose()
    n = len(results) or 1
    gens = sum(r.gens for r in results)
    summary = {
        "instruction_bytes": len(live_instruction.encode("utf-8")),
        "tool_bytes": len(json.dumps([{"name": t.name, "description": t.description, "parameters": t.parameters}
                                      for t in live_specs], ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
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
        "worker_usd": round(sum(r.worker_usd for r in results), 4),
        "worker_calls": sum(r.worker_calls for r in results),
        "total_usd": round(sum(r.billed_usd + r.worker_usd for r in results), 4),
        "billed_usd_per_request": round(sum(r.billed_usd for r in results) / n, 5),
        "total_usd_per_request": round(sum(r.billed_usd + r.worker_usd for r in results) / n, 5),
        "billed_usd_per_hour": round(sum(r.billed_usd for r in results) / n * REQUESTS_PER_HOUR, 2),
        "total_usd_per_hour": round(sum(r.billed_usd + r.worker_usd for r in results) / n * REQUESTS_PER_HOUR, 2),
        "reminders": sum(r.reminders for r in results),
        "first_word_s_median": _median([r.first_word_s for r in results]),
        "total_s_median": _median([r.total_s for r in results]),
        "first_word_s": [r.first_word_s for r in results],
        "total_s": [r.total_s for r in results],
        "picked": sum(r.picked for r in results),
        "args_ok": sum(r.args_ok for r in results),
        "finished": sum(r.finished for r in results),
        "cases": [r.__dict__ for r in results],
    }
    return summary


LONG_ASK = "Tell me about the history of Cairo, from its founding to today, in detail."
CUT_IN = "Stop. What time is it in Tokyo right now?"


async def interrupts(trials: int) -> dict[str, Any]:
    """How fast Google stops Voxling when the user talks over it: a long answer starts, 2 s later the user speaks
    (Windows' voice); from the first sound of their speech to the service's "interrupted", and to the last audio
    it sent. (Voxling also stops its speaker on its own, locally, when it hears the user: not measured here.)"""
    key = read_key()
    live_instruction, live_specs = build(lean=True) if LEAN else build()
    out: list[dict[str, float | None]] = []
    for _ in range(trials):
        b = BenchBackend(api_key=key, language="en", **({"thinking_level": THINKING} if THINKING else {}))
        await b.connect(live_instruction, live_specs)
        q: asyncio.Queue = asyncio.Queue()

        async def pump(b: Any = b, q: asyncio.Queue = q) -> None:
            async for ev in b.events():
                ev.at = time.monotonic()
                await q.put(ev)

        task = asyncio.create_task(pump())
        await b.send_text(LONG_ASK)
        first = cut = stopped = last_audio = None
        marks: dict[str, float] = {}
        talking: asyncio.Task | None = None
        t0 = time.monotonic()
        while time.monotonic() - t0 < 40:
            try:
                ev = await asyncio.wait_for(q.get(), 0.2)
            except (TimeoutError, asyncio.TimeoutError):
                ev = None
            if ev is not None and ev.kind == "audio":
                first = first or ev.at
                last_audio = ev.at
            if ev is not None and ev.kind == "interrupted" and talking is not None and stopped is None:
                stopped = ev.at
            if first and talking is None and time.monotonic() - first > 2.0:
                talking = asyncio.create_task(speak(b, CUT_IN, marks, lead=2, tail=30))
            if talking is not None and talking.done() and (stopped or time.monotonic() - marks.get("start", t0) > 8):
                break
        cut = marks.get("start")
        out.append({"interrupted_s": round(stopped - cut, 2) if stopped and cut else None,
                    "last_audio_s": round(last_audio - cut, 2) if last_audio and cut else None})
        print("interrupt", out[-1], flush=True)
        await b.close()
        task.cancel()
    return {"interrupt": out, "interrupted_s_median": _median([o["interrupted_s"] for o in out])}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--only", default="", help="request numbers, e.g. 2,3")
    p.add_argument("--no-frames", action="store_true")
    p.add_argument("--max-usd", type=float, default=1.5, help="stop starting requests past this spend")
    p.add_argument("--out", default="", help="write the results here as JSON")
    p.add_argument("--label", default="")
    p.add_argument("--sizes", action="store_true", help="only print the instruction and tool sizes (free)")
    p.add_argument("--src", default="", help="the src folder of the Voxling to measure (default: this one)")
    p.add_argument("--chains", action="store_true", help="the long-chain requests (CHAINS) instead of CASES")
    p.add_argument("--all", action="store_true", help="CASES and CHAINS together")
    p.add_argument("--voice", action="store_true", help="speak each request (Windows text-to-speech) instead of typing")
    p.add_argument("--worker", default="", help="run task op delegate on the job worker with this model "
                   "(e.g. gemini-4-hydrogen); without it a delegated job is not simulated")
    p.add_argument("--remind", type=int, default=2, help="reminders when a request stops unfinished (0: none)")
    p.add_argument("--lean", action="store_true", help="the lean live model: it only talks, the worker does every job")
    p.add_argument("--thinking", default="", help="the live model's thinking level, e.g. minimal")
    p.add_argument("--interrupt", type=int, default=0, help="only the interruption test, this many times")
    p.add_argument("--act-lists", action="store_true", help="act lists the controls after a scroll (lever 2)")
    p.add_argument("--trim", default="", help="trigger,target tokens of the context trim, e.g. 40000,20000")
    args = p.parse_args(argv)
    if args.trim:
        from voxling.brain.live import gemini

        gemini.CONTEXT_TRIGGER_TOKENS, gemini.CONTEXT_TARGET_TOKENS = (int(x) for x in args.trim.split(","))
    if args.sizes:
        instruction, specs = build(lean=args.lean)
        tool_bytes = len(json.dumps([{"name": t.name, "description": t.description, "parameters": t.parameters}
                                     for t in specs], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        print(f"instruction {len(instruction.encode('utf-8'))} bytes, tools {len(specs)} ({tool_bytes} bytes)")
        return 0
    global VOICE, REMIND, LEAN, THINKING
    VOICE, REMIND, LEAN, THINKING = args.voice, args.remind, args.lean, args.thinking
    NavWorld.act_lists = args.act_lists
    pool = CASES + CHAINS if args.all else CHAINS if args.chains else CASES
    if args.worker:
        WORKER.update(key=read_key(), model=args.worker, quiet_start=True)  # as the session sends it
    if args.interrupt:
        result = asyncio.run(interrupts(args.interrupt))
        print(json.dumps(result, indent=1))
        if args.out:
            Path(args.out).write_text(json.dumps(result, indent=1), encoding="utf-8")
        return 0
    picked = [int(x) for x in args.only.split(",") if x.strip()] if args.only else list(range(1, len(pool) + 1))
    cases = [pool[i - 1] for i in picked]
    summary = asyncio.run(bench(cases, frames=not args.no_frames, max_usd=args.max_usd))
    summary["label"] = args.label
    print(json.dumps({k: v for k, v in summary.items() if k != "cases"}, indent=1))
    if args.out:
        Path(args.out).write_text(json.dumps(summary, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    raise SystemExit(main())
