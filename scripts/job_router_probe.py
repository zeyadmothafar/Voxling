"""Probe: can the decision model (gemini-decision-2) route a request before the live model acts?

    python scripts/job_router_probe.py --reps 2 --out router.json

Each request is labelled by hand: ``answer`` (no tool), ``one`` (one skill or one act line), ``job`` (two or more
steps) or ``screen`` (work inside an app no skill covers). With "Hand multi-step jobs to a worker" what matters is
hand off (job, screen) or not (one, answer). The decision model gets the request and the window in front as text
(no picture), one choice question; this measures how often it agrees with the label and how long it takes.
Costs a fraction of a cent on the user's Gemini key (read as the app reads it, never printed).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("VOXLING_HOME", tempfile.mkdtemp(prefix="voxling-router-probe-"))

# (request, label, the window in front)
CASES = [
    ("Sort this table by sales from largest to smallest, then add a column chart of the sales.", "job", "Excel"),
    ("Add a total row under the sales, make the header row bold, and save the workbook in Documents as Sales 2026.",
     "job", "Excel"),
    ("Make a Word report from this sheet with the table and a short summary, and save it on my desktop.", "job",
     "Excel"),
    ("Turn my Word document Q3 Review into a four slide PowerPoint deck and save it in Documents.", "job", ""),
    ("Search for the James Webb telescope's latest discovery, open the best result, and tell me the main point.",
     "job", "Chrome"),
    ("Open the Wikipedia pages for Lyon and Marseille in two tabs and tell me which city has more people.", "job",
     "Chrome"),
    ("Open each of the top five news stories in its own tab, summarize each one, and put each summary in a "
     "separate Word document.", "job", "Chrome"),
    ("How many PDF files are in my Downloads folder? Put them all in one zip file on my desktop.", "job", ""),
    ("Find the file budget draft in my Documents, rename it to Budget 2027, and move it to the desktop.", "job", ""),
    ("Read the meeting notes text file on my desktop and draft an Outlook email to dana@example.com with the "
     "action items.", "job", ""),
    ("Save this file on my desktop. Then open Gmail, put a summary of this file in the email body, and attach the "
     "file to the email.", "job", "Excel"),
    ("Look up the populations of the three largest cities in Spain and put them in a new Excel sheet with a bar "
     "chart.", "job", "Chrome"),
    ("Make a three slide deck from the Q3 notes file on my desktop, save it in Documents, and attach it to a Gmail "
     "draft to team@example.com.", "job", ""),
    ("احفظ هذا الملف في المستندات باسم مبيعات، ثم اصنع مستند وورد فيه جدول البيانات وملخص قصير.", "job", "Excel"),
    ("افتح صفحة ويكيبيديا عن مدينة ليون وقل لي كم عدد سكانها.", "job", "Chrome"),
    ("Set the volume to thirty percent and turn on dark mode.", "job", ""),
    ("Open Notepad.", "one", ""),
    ("What's the capital of Australia?", "answer", ""),
    ("In Notepad, replace every word cat with dog, then save the file.", "screen", "Notepad"),
    ("In Notepad, add a new last line that says Meeting moved to Friday, then save the file.", "screen", "Notepad"),
    ("Fill in the sign-up form with the name Sam Lee, the email sam@example.com and the city Leeds, tick Send me "
     "news, then submit it.", "screen", "Sign up"),
    ("In the Sketch window, use the View menu to set the zoom to 200%.", "screen", "Sketch"),
    ("In Settings, turn on night light and set it to start at 9 pm.", "screen", "Settings"),
    ("In Calculator, switch to scientific mode and work out the square root of 2.", "screen", "Calculator"),
    ("Open the new Teams calendar and add a meeting with Priya tomorrow at 10.", "screen", "Teams"),
    # one step
    ("Save this workbook.", "one", "Excel"),
    ("Make the volume louder.", "one", ""),
    ("Open my Downloads folder.", "one", ""),
    ("Summarize this page.", "one", "Chrome"),
    ("Close this window.", "one", "Notepad"),
    ("Click the Submit button.", "one", "Sign up"),
    ("Sort column B from A to Z.", "one", "Excel"),
    ("Open YouTube.", "one", "Chrome"),
    ("Draft a Gmail email to sam@example.com saying I'll be late.", "one", "Chrome"),
    ("أغلق هذه النافذة.", "one", "Notepad"),
    ("Abre la carpeta de descargas.", "one", ""),
    # answers
    ("What time is it in Tokyo?", "answer", ""),
    ("What's on my screen right now?", "answer", "Excel"),
    ("How do I make a pivot table?", "answer", "Excel"),
    ("Thanks, that's all.", "answer", ""),
    ("ما هي عاصمة فرنسا؟", "answer", ""),
    # continue
    ("Continue.", "job", "Word"),
]

QUESTION = (
    "A user said this to a voice assistant that works on their Windows PC. How must it be done? answer: no action "
    "on the PC, just a spoken answer (a question, a thank you, describing the screen). one: exactly one action (one "
    "skill such as open a folder, save, set the volume, draft one email; or one click or key). job: two or more "
    "actions in a row (save and then email, search and then open and read, make and then save or attach, several "
    "files or pages, or continuing an unfinished job). screen: work inside one app window that has no direct "
    "command (filling a form, menus, dialogs, settings pages, editing text in Notepad, an unknown app).")


async def main_async(args: argparse.Namespace) -> list[dict]:
    from voxling.brain.decide import Question, decision_backend
    from voxling.core.config import Settings
    from voxling.win.credentials import CredentialStore

    s = Settings()
    backend = decision_backend(s, CredentialStore())
    if backend is None:
        raise SystemExit("no decision model (a Gemini key is needed)")
    rows = []
    q = Question("route", "choice", QUESTION, options={"answer": "", "one": "", "job": "", "screen": ""})
    for rep in range(args.reps):
        for request, label, window in CASES:
            context = (f"The window in front: {window}.\n" if window else "") + f"The user said: {request}"
            t = time.perf_counter()
            try:
                out = await backend.ask(None, context, [q])
                a = out.get("route")
                choice, probs = (a.choice, a.probabilities) if a else (None, {})
            except Exception as exc:  # noqa: BLE001
                choice, probs = f"error {type(exc).__name__}", {}
            ms = (time.perf_counter() - t) * 1000
            rows.append({"request": request, "label": label, "choice": choice, "ms": round(ms),
                         "p": {k: round(v, 3) for k, v in probs.items()}, "rep": rep})
            print(f"{label:6} -> {str(choice):6} {ms:5.0f} ms  {request[:70]}", flush=True)
    await getattr(backend, "aclose", lambda: asyncio.sleep(0))()
    return rows


def summary(rows: list[dict]) -> dict:
    hand = {"job", "screen"}
    exact = sum(r["choice"] == r["label"] for r in rows)
    route = sum((r["choice"] in hand) == (r["label"] in hand) for r in rows)
    missed = [r["request"][:60] for r in rows if r["label"] in hand and r["choice"] not in hand]
    extra = [r["request"][:60] for r in rows if r["label"] not in hand and r["choice"] in hand]
    ms = sorted(r["ms"] for r in rows)
    return {"n": len(rows), "exact": exact, "hand_off_right": route, "missed_hand_offs": missed,
            "needless_hand_offs": extra, "median_ms": ms[len(ms) // 2] if ms else None, "worst_ms": ms[-1] if ms else None}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--out", default="")
    args = p.parse_args()
    rows = asyncio.run(main_async(args))
    out = summary(rows)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if args.out:
        Path(args.out).write_text(json.dumps({"summary": out, "rows": rows}, indent=1, ensure_ascii=False),
                                  encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
