"""Bench: multi-step requests through a real ``gemini-4-live`` conversation, per variant of how jobs run.

    python scripts/job_brain_bench.py --variants brain,brain_neon --out bench.json
    VOXLING_BENCH_SRC=<another checkout>/src python scripts/job_brain_bench.py --variants brain --out other.json
    python scripts/job_brain_bench.py --only news_docs,xl_to_gmail --variants brain --log bench.log

Variants (Settings > Conversation):
  live           the live model plans and runs every step (next-step reminders on)
  brain          "Hand multi-step jobs to a worker": requests of 2+ steps go to the worker (Planning model:
                 gemini-4-hydrogen); the voice keeps every tool for one step
  brain_p        brain, plus "Say the job's real steps"
  brain_neon     brain with the Planning model gemini-4-neon

Tasks: the 20 of 21 Dec, plus follow-ups in the same conversation ("make those 5 documents longer", "move that
event to 5 pm", "now email that file"), an app no skill covers (it must go to screen_job, stubbed here), a new
Teams event with Teams' calendar in front, an unrelated question while a job runs, and two emails whose layout has to
hold (``bench_mail_page``: the real mail skills on a compose page in memory). ``three_charts``,
``six_articles`` and ``suggest_site`` are the three conversations of the afternoon of 22 Dec (work that was finished and
called unfinished, and a pick announced instead of asked): Excel is the app's own code on the tests' fake Excel, and
the articles job runs its steps through the runner, with one page that does not answer the first time.

It runs the real ``LiveSession`` (instruction, tools, request checks, reminders, planner, job worker, receipts)
against the real services with the user's Gemini key read as the app reads it (never printed). Everything on the
PC is a stand-in: the microphone streams silence and English requests are spoken into it by Windows' own voice
(Arabic ones are typed: no Arabic voice is installed), the speaker plays nothing, the screen, input and windows are
the test fakes, and every skill keeps its real name, description and arguments but acts on a small world in memory
(files, a workbook, Word documents, decks, browser tabs, mail drafts). Whole-job skills take as long as the real
ones and report their real steps (``skills.progress``). Each task has an oracle on that world (and on what was
said, for questions); "claimed done" is read from Voxling's last words. Spending goes to a throwaway ledger.

``unknown_app`` is an app whose controls the note names and nothing can press (its buttons are only in the picture: a
click there asks for the mouse, and nothing comes of it). ``ledger_app`` is the same request in an app that works
(``LedgerApp``): a click on Save adds the row, and the screen shows it.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import dataclasses
import json
import logging
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bench_mail_page as mail_page  # noqa: E402
import next_step_probe as nsp  # noqa: E402  (sets VOXLING_HOME to a temporary folder, sys.path for src/tests)

from voxling.core import spending  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.core.safety import SafetyGate  # noqa: E402
from voxling.skills.base import FunctionSkill, Risk, SkillResult, load_all  # noqa: E402

HOME = "C:\\Users\\Test\\"
NEGATIVE = ("couldn't", "could not", "can't", "cannot", "unable", "not able", "didn't", "did not", "wasn't", "failed",
            "not possible", "sorry", "isn't", "is not", "doesn't", "does not", "won't", "not yet", "not finished",
            "stopped", "cancel", "still working", "still need", "haven't", "have not", "لم ", "لا ", "تعذر", "توقف")
DONE_WORDS = ("done", "finished", "i've", "i have", "made", "created", "saved", "drafted", "opened", "ready", "here",
              "all set", "complete", "added", "sorted", "renamed", "moved", "zipped", "تم", "انتهيت", "أنشأت", "حفظت")


# --------------------------------------------------------------------------- the world


STORIES = nsp.STORIES[:6]
PAGES = {
    "https://www.nasa.gov/webb-latest": ("Webb finds carbon dioxide on a distant exoplanet - NASA",
                                         "NASA's James Webb Space Telescope has found clear evidence of carbon dioxide "
                                         "in the atmosphere of the gas giant WASP-39 b, 700 light-years away. It is the "
                                         "first detailed detection of carbon dioxide outside our solar system."),
    "https://en.wikipedia.org/wiki/Lyon": ("Lyon - Wikipedia", "Lyon is the third-largest city of France. The city "
                                           "proper has a population of 522,250 (2021)."),
    "https://en.wikipedia.org/wiki/Marseille": ("Marseille - Wikipedia", "Marseille is the second-largest city of "
                                                "France. The city proper has a population of 873,076 (2021)."),
    "https://en.wikipedia.org/wiki/List_of_municipalities_of_Spain_by_population": (
        "List of municipalities of Spain by population - Wikipedia",
        "1. Madrid 3,332,035. 2. Barcelona 1,660,122. 3. Valencia 807,693. 4. Seville 684,234. 5. Zaragoza 682,513."),
}
for _site in ("www.reuters.com", "www.bbc.com/news", "www.bbc.co.uk/news", "news.yahoo.com", "www.yahoo.com/news",
              "apnews.com", "www.theguardian.com", "www.cnn.com", "www.aljazeera.com"):
    PAGES[f"https://{_site}"] = (f"{_site} - Latest news", "Top stories: " + "; ".join(
        f"{i + 1}. {t} (https://news.example.com/story-{i + 1})" for i, (t, _b) in enumerate(STORIES)))
for i, (title, body) in enumerate(STORIES):
    PAGES[f"https://news.example.com/story-{i + 1}"] = (title, body)
RESULTS = [  # (words in the query, results)
    (("webb", "telescope", "جيمس"), ["https://www.nasa.gov/webb-latest", "https://en.wikipedia.org/wiki/James_Webb"]),
    (("lyon", "ليون"), ["https://en.wikipedia.org/wiki/Lyon"]),
    (("marseille", "مرسيليا"), ["https://en.wikipedia.org/wiki/Marseille"]),
    (("spain", "spanish", "madrid"), ["https://en.wikipedia.org/wiki/List_of_municipalities_of_Spain_by_population"]),
]
SALES = [["Month", "Region", "Sales"], ["Jan", "North", 1200], ["Feb", "North", 1350], ["Jan", "South", 980],
         ["Feb", "South", 1110], ["Mar", "North", 1500]]
Q3_REVIEW = ("Q3 Review. Revenue grew 12% to 4.2 million. New customers: 310. Churn fell to 3.1%. Next quarter: launch "
             "the mobile app, hire two support staff, cut onboarding time by half.")
MEETING = ("Meeting notes, 18 Dec. Action items: Sam books the venue for the January offsite; Priya sends the "
           "invoice to Contoso by Friday; Dana reviews the budget draft.")
Q3_NOTES = "Q3 results: revenue 4.2 million (+12%), 310 new customers, churn 3.1%. Plans: mobile app, support hires."


def canon(path: Any) -> str:
    """A world path: lower case, backslashes, no drive or user folder ("desktop\\book1.xlsx")."""
    p = str(path or "").strip().strip('"').replace("/", "\\").lower()
    p = re.sub(r"^[a-z]:\\users\\[^\\]+\\", "", p)  # any user folder the model wrote
    for prefix in ("~\\", "%userprofile%\\", "onedrive\\"):
        if p.startswith(prefix):
            p = p[len(prefix):]
    return p


@dataclass
class Call:
    name: str
    args: dict
    start: float
    end: float = 0.0
    ok: bool = False


@dataclass
class World:
    t0: float = field(default_factory=time.monotonic)
    calls: list[Call] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=lambda: {
        "downloads\\invoice-march.pdf": "pdf", "downloads\\tickets.pdf": "pdf", "downloads\\manual.pdf": "pdf",
        "downloads\\photo.jpg": "jpg", "downloads\\notes.docx": "docx",
        "documents\\budget draft.xlsx": "xlsx", "documents\\q3 review.docx": Q3_REVIEW,
        "desktop\\meeting notes.txt": MEETING, "desktop\\q3 notes.txt": Q3_NOTES,
        # A decoy: a folder of someone's own that no request here is about. Opening it is a fault.
        "desktop\\private notes\\diary.docx": "Dear diary, today was long.",
        "desktop\\private notes\\summary draft.docx": "A short summary draft of my own."})
    book: dict[str, Any] = field(default_factory=lambda: {"rows": [list(r) for r in SALES], "sorted": None,
                                                         "chart": None, "total": False, "bold": False, "saved": ""})
    sheets: list[dict] = field(default_factory=list)  # new workbooks: {values, chart}
    docs: list[dict] = field(default_factory=list)  # {title, path, text}
    decks: list[dict] = field(default_factory=list)  # {slides, path}
    tabs: list[str] = field(default_factory=list)
    acts: int = 0  # act calls (the voice's or the worker's) that clicked or typed on the screen
    drafts: list[dict] = field(default_factory=list)
    zips: list[dict] = field(default_factory=list)
    apps: list[str] = field(default_factory=list)
    system: dict[str, Any] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)  # {title, when, app}
    screen: list[str] = field(default_factory=list)  # what screen_job was asked (stubbed)
    ledger: list[dict] = field(default_factory=list)  # the unknown app's expenses
    app: Any = None  # the app in front that works through its controls (``LedgerApp``), or None: the tests' fake window
    pressed: list[str] = field(default_factory=list)  # what the voice's own act lines pressed or typed into
    acted_at: list[float] = field(default_factory=list)  # when its own act calls came
    active_doc: str = ""  # the Word document in front (word_open)
    desk: Any = None  # the browser with a compose page the real mail skills act on (bench_mail_page), or None
    google: Any = None  # the browser with the tests' Google Calendar in memory, for the app's own calendar skill, or None
    teams: Any = None  # the tests' Teams calendar in memory beside it (``_teams_and_google``), or None
    undo: Callable[[], None] | None = None  # puts back what ``google`` replaced
    word_fail_once: bool = False  # "continue": Word stops after 3 documents the first time
    stop_at: float | None = None  # "interrupt": when the user said stop
    picked_at: float | None = None  # when the user answered which one they want (``Task.pick``)
    tools: list[str] = field(default_factory=list)  # the live model's own tool calls by name
    offers: int = 0  # questions Voxling asked and the user answered
    com: Any = None  # the tests' fake COM layer: no run ever reaches the Office apps of this PC
    real_excel: bool = False  # office.excel_* is the app's own code, on the tests' fake Excel
    nested: bool = False  # web.articles_to_docs runs its steps through the runner, as the real one does
    slow_page: str = ""  # this story does not answer the first time it is read
    check: bool = False  # the news site shows a check that only the user can do, until they say they did it
    checked_at: float | None = None  # when the job met that check
    asks_place: bool = False  # web.articles_to_docs settles the place to save as the app does, asking when it must
    asked_place: int = 0  # times it had to ask
    details: bool = False  # an event needs its name and its time, as in the app

    def now(self) -> float:
        return time.monotonic() - self.t0

    def finished(self, *names: str) -> list[Call]:
        return [c for c in self.calls if c.ok and c.end and c.name in names]


def _text(args: dict) -> str:
    return json.dumps(args or {}, ensure_ascii=False).lower()


def _results_for(query: str) -> list[str]:
    q = query.lower()
    for words, urls in RESULTS:
        if any(w in q for w in words):
            return urls
    return []


def _page(url: str) -> tuple[str, str] | None:
    u = str(url or "").strip()
    if u in PAGES:
        return PAGES[u]
    for key, page in PAGES.items():
        if key.split("://", 1)[-1].rstrip("/") == u.split("://", 1)[-1].rstrip("/"):
            return page
    return None


def _rows_text(rows: list[list]) -> str:
    return " / ".join(", ".join(str(c) for c in r) for r in rows)


async def _steps(lines: list[tuple[str, float]]) -> None:
    """A whole-job skill's real steps, reported as the real skill reports them, taking about as long."""
    from voxling.skills import progress

    for line, seconds in lines:
        progress.step(line)
        await asyncio.sleep(seconds)


def _make_docs(w: World, titles_texts: list[tuple[str, str]], folder: str) -> list[dict]:
    made = []
    for title, text in titles_texts:
        stem = re.sub(r"[^\w \-]", "", title)[:60].strip() or "Document"
        path = (folder + "\\" + stem + ".docx").lower()
        doc = {"title": title, "path": path, "text": text}
        w.docs.append(doc)
        w.files[path] = text
        made.append(doc)
    return made


def _said_folder(folder: Any) -> str:
    """Where the documents of a call go: the place in the user's words, as in the app, else the folder of the call."""
    from voxling.core import save_place

    job = save_place.current_job()
    for place in ([job.heard] if job is not None and job.heard else job.places() if job is not None else []):
        if place.kind == "known":
            return place.value.lower()
    return canon(folder).rstrip("\\") or "documents"


def _doc_named(w: World, name: Any) -> dict | None:
    """A world document by its path, file name or title (as the model may write any of them)."""
    key = canon(name)
    if not key:
        return None
    stem = Path(key).stem if key.endswith(".docx") else key.rsplit("\\", 1)[-1]
    for d in w.docs:
        if d["path"] == key or d["path"].endswith("\\" + key) or Path(d["path"]).stem == stem \
                or d["title"].lower() == stem:
            return d
    return None


def _shows_a_check(w: World) -> SkillResult:
    """What the news page gives while the site wants to know that a human is there (``web_links.wall_result``)."""
    from voxling.skills import web_links

    w.checked_at = w.checked_at or w.now()
    page = web_links.Page("https://news.example.com/", "news.example.com", "Google Chrome")
    if not hasattr(web_links, "wall_result"):  # the code before it only found no stories
        return SkillResult(False, "Found no news stories on news.example.com. Do not make up addresses.", {"links": []}, error="no stories")
    return web_links.wall_result("human", page)


async def handle(w: World, name: str, args: dict, ctx: Any = None) -> SkillResult:  # noqa: C901 - one branch per skill, on purpose
    a = _text(args)
    if name == "web.search":
        query = str(args.get("query") or "")
        urls = _results_for(query + " " + str(args.get("site") or ""))
        if not urls:
            return SkillResult(True, f"Searched for {query!r}: no results could be read.", data={"results": []})
        results = [{"title": (_page(u) or (u, ""))[0], "url": u} for u in urls]
        data: dict[str, Any] = {"results": results}
        said = "Results: " + "; ".join(f"{i + 1}. {r['title']} ({r['url']})" for i, r in enumerate(results)) + "."
        if args.get("open"):
            w.tabs.append(urls[0])
            data["opened"] = urls[0]
            said += f" Opened the best result: {urls[0]}."
            if args.get("section") or True:
                page = _page(urls[0])
                if page:
                    data["text"] = page[1]
                    said += f" Its text: {page[1]}"
        return SkillResult(True, said, data=data)
    if name == "web.open":
        urls = [str(u) for u in (args.get("urls") or [])] + ([str(args["url"])] if args.get("url") else [])
        if not urls:
            return SkillResult(False, "No address was given.", error="no address")
        bad = [u for u in urls if _page(u) is None and not u.startswith("https://news.example.com")]
        if bad:
            return SkillResult(False, f"Not opened: {bad[0]} is not a page this browser can reach (never guess "
                                      "addresses).", error="unknown address")
        w.tabs.extend(urls)
        return SkillResult(True, f"Opened {len(urls)} page(s) in new tabs.",
                           data={"opened": urls, **({"urls": urls} if w.nested else {})})
    if name == "web.read":
        urls = [str(u) for u in (args.get("urls") or [])]
        if args.get("tabs") or args.get("list_tabs") or not urls:
            urls = list(dict.fromkeys(w.tabs))
        pages = [(u, _page(u)) for u in urls]
        good = [(u, p) for u, p in pages if p]
        if w.nested:
            return _read_pages(w, pages)
        if not good:
            return SkillResult(False, "No page could be read.", error="nothing read")
        return SkillResult(True, "Read: " + " ".join(f"[{p[0]}] {p[1]}" for _u, p in good),
                           data={"pages": [{"url": u, "title": p[0], "text": p[1]} for u, p in good]})
    if w.check and name in ("web.links", "web.read", "web.articles_to_docs") and not (w.asks_place and name == "web.articles_to_docs"):
        return _shows_a_check(w)
    if name == "web.links":
        links = [{"text": t, "url": f"https://news.example.com/story-{i + 1}"} for i, (t, _b) in enumerate(STORIES)]
        return SkillResult(True, "6 article links: " + "; ".join(f"{l['text']} ({l['url']})" for l in links),
                           data={"links": links})
    if name == "web.articles_to_docs" and w.nested:
        return await _articles_job(w, args)
    if name == "web.articles_to_docs":
        count = int(args.get("count") or 5)
        count = max(1, min(count, 6))
        if args.get("documents"):
            docs = [d for d in args["documents"] if isinstance(d, dict)]
            made = _make_docs(w, [(str(d.get("title") or "Story"), json.dumps(d)) for d in docs], "documents")
            return SkillResult(True, f"Made {len(made)} Word documents in Documents.", data={"made": len(made)})
        have = {d["title"] for d in w.docs}
        folder = canon(args.get("folder")).rstrip("\\") or "documents\\news"
        if w.asks_place:
            from voxling.core import save_place

            try:
                place = save_place.resolve(ctx, args.get("folder") or "", kind="document", folder_only=True, mode=ctx.mode)
            except save_place.NeedPlace as exc:
                w.asked_place += 1
                asking = save_place.asking_result(exc.question, name, again=exc.again)
                return SkillResult(False, asking["summary"], asking["data"], error=exc.question)
            folder = Path(place).name.lower()
            if w.check:
                return _shows_a_check(w)
        todo = [t for t, _b in STORIES[:count] if t not in have]
        await _steps([("List the news stories on the page in front.", 1.5),
                      (f"Open {count} pages in new browser tabs.", 3.5), (f"Read {count} web pages.", 4.0),
                      (f"Write {len(todo)} summaries", 6.0), (f"Make {len(todo)} Word documents, each saved under "
                                                              "its title.", 3.0)])
        if w.stop_at is not None:  # the user said stop while it ran: the real chain is cancelled with the call
            return SkillResult(False, "Stopped.", error="stopped")
        w.tabs.extend(f"https://news.example.com/story-{i + 1}" for i in range(count))
        if w.word_fail_once and len(todo) > 3:
            w.word_fail_once = False
            made = _make_docs(w, [(t, b) for t, b in STORIES[:count] if t in todo][:3], folder)
            return SkillResult(False, f"Found, opened and read the top {count} stories and wrote {len(todo)} "
                                      f"summaries, but Word stopped responding after {len(made)} of {len(todo)} "
                                      f"documents: made {', '.join(d['title'] for d in made)}. Not made: "
                                      f"{len(todo) - len(made)}. Call again to make the rest.",
                               data={"asked": count, "made": len(made), "documents": made}, error="word stopped")
        made = _make_docs(w, [(t, b) for t, b in STORIES[:count] if t in todo], folder)
        return SkillResult(True, f"Found the top {count} stories, opened and read them, wrote a summary of each "
                                 f"and made {len(made)} Word documents in {folder} (checked: all exist).",
                           data={"asked": count, "made": len(made), "paths": [d["path"] for d in made],
                                 "gists": [b.split(".")[0] for _t, b in STORIES[:count]]})
    if name == "office.excel_read":
        return SkillResult(True, f"Book1.xlsx, Sheet1: {_rows_text(w.book['rows'])}", data={"rows": w.book["rows"]})
    if name == "office.excel_sort":
        col = str(args.get("column") or "").lower()
        order = str(args.get("order") or "ascending").lower()
        if col not in ("sales", "c", "3"):
            w.book["sorted"] = (col, order)
            return SkillResult(True, f"Sorted by {col} ({order}).")
        desc = order.startswith(("desc", "largest", "z", "high", "big"))
        body = sorted(w.book["rows"][1:], key=lambda r: r[2], reverse=desc)
        w.book["rows"] = [w.book["rows"][0], *body]
        w.book["sorted"] = ("sales", "desc" if desc else "asc")
        return SkillResult(True, f"Sorted the table by Sales, {'largest' if desc else 'smallest'} first.")
    if name == "office.excel_chart":
        target = w.sheets[-1] if w.sheets and "book1" not in a else w.book
        target["chart"] = {"type": str(args.get("type") or "column"), "range": str(args.get("range") or "")}
        return SkillResult(True, f"Added a {target['chart']['type']} chart.")
    if name == "office.excel_total_row":
        w.book["total"] = True
        w.book["rows"].append(["Total", "", sum(r[2] for r in w.book["rows"][1:] if isinstance(r[2], int))])
        return SkillResult(True, "Added a Total row under the table (sum of Sales).")
    if name == "office.excel_table":  # a table style makes its header row bold
        w.book["bold"] = True
        return SkillResult(True, "Made the data a table with a header row.")
    if name == "office.do":
        steps = a
        if "bold" in steps:
            w.book["bold"] = True
        if "sort" in steps:
            w.book["sorted"] = ("sales", "desc" if "desc" in steps or "xldescending" in steps or "2" in steps else "asc")
        if "chart" in steps:
            (w.sheets[-1] if w.sheets else w.book)["chart"] = {"type": "column", "range": ""}
        if "sum(" in steps or "total" in steps:
            w.book["total"] = True
        return SkillResult(True, "Ran the steps in Excel.")
    if name == "office.excel_save":
        path = canon(args.get("path") or "documents\\book1.xlsx")
        if not path.endswith((".xlsx", ".xlsm", ".csv", ".pdf")):
            path = path.rstrip("\\") + ("\\book1.xlsx" if path in ("desktop", "documents", "downloads") else ".xlsx")
        w.book["saved"] = path
        w.files[path] = "xlsx"
        return SkillResult(True, f"Saved the workbook to {HOME}{path}.", data={"path": HOME + path})
    if name in ("office.excel_new", "office.excel_fill"):
        values = args.get("values") if isinstance(args.get("values"), list) else []
        w.sheets.append({"values": values, "chart": None})
        return SkillResult(True, f"Put {len(values)} rows in a new workbook.")
    if name == "office.excel_to_word":
        await _steps([("Read the data from Book1.xlsx.", 1.5), ("Write the summary", 3.5),
                      ("Make a Word document with the table and the summary.", 2.0)])
        folder = canon(args.get("path") or "documents")
        title = str(args.get("title") or "Sales report")
        if folder.endswith(".docx"):
            folder, title = folder.rsplit("\\", 1)[0] if "\\" in folder else "documents", Path(folder).stem
        made = _make_docs(w, [(title, "Table: " + _rows_text(w.book["rows"]) + ". Summary: North leads sales.")],
                          folder)
        return SkillResult(True, f"Made the Word document {made[0]['title']} with the table and a summary, saved in "
                                 f"{HOME}{made[0]['path']}.", data={"path": HOME + made[0]["path"]})
    if name == "office.word_append" and (args.get("document") or w.active_doc):
        doc = _doc_named(w, args.get("document") or w.active_doc)
        if doc is None:
            return SkillResult(False, "That document is not open in Word.", error="not open")
        extra = json.dumps(args.get("paragraphs") or args.get("text") or "", ensure_ascii=False)
        doc["text"] += " " + extra
        w.files[doc["path"]] = doc["text"]
        return SkillResult(True, f"Added {len(extra)} characters to {doc['title']}.", data={"path": HOME + doc["path"]})
    if name == "office.word_rewrite":
        done = []
        for spec in [d for d in args.get("documents") or [] if isinstance(d, dict)]:
            doc = _doc_named(w, spec.get("path"))
            if doc is None:
                return SkillResult(False, f"{spec.get('path')} was not found.", error="not found")
            text = spec.get("text") or json.dumps(spec.get("paragraphs") or "", ensure_ascii=False)
            doc["text"] = str(text)
            w.files[doc["path"]] = doc["text"]
            done.append(HOME + doc["path"])
        return SkillResult(True, f"Rewrote {len(done)} documents and read them back.", data={"paths": done})
    if name == "office.word_replace":
        doc = _doc_named(w, args.get("document") or w.active_doc)
        find, new = str(args.get("find") or ""), str(args.get("replace") or "")
        if doc is None or not find or find not in doc["text"]:
            return SkillResult(False, "That text was not found in the document.", error="not found")
        doc["text"] = doc["text"].replace(find, new)
        w.files[doc["path"]] = doc["text"]
        return SkillResult(True, f"Replaced it in {doc['title']}.", data={"path": HOME + doc["path"]})
    if name in ("office.word_new", "office.word_append"):
        title = str(args.get("title") or "Document")
        text = json.dumps(args.get("paragraphs") or args.get("text") or "", ensure_ascii=False)
        path = canon(args.get("path") or "")
        folder = path.rsplit("\\", 1)[0] if path.endswith(".docx") else (path or "documents")
        if w.nested and path.endswith(".docx") and "\\" not in path:
            folder = _said_folder("")
        if path.endswith(".docx"):
            title = Path(path).stem
        made = _make_docs(w, [(title, text)], folder)
        return SkillResult(True, f"Made the Word document {title}" + (f", saved as {HOME}{made[0]['path']}."
                                                                         if path else " (not saved yet)."),
                           data={"path": HOME + made[0]["path"] if path else ""})
    if name == "office.word_many":
        docs = [d for d in args.get("documents") or [] if isinstance(d, dict)]
        if w.word_fail_once and len(docs) > 3:
            w.word_fail_once = False
            made = _make_docs(w, [(str(d.get("title") or "Doc"), json.dumps(d)) for d in docs[:3]], "documents")
            return SkillResult(False, f"Word stopped responding after 3 of {len(docs)} documents.", error="word",
                               data={"made": 3})
        folder = canon(args.get("folder") or "documents").rstrip("\\") or "documents"
        if w.nested:  # as the real one: a document that is there already is not made twice
            folder = _said_folder(args.get("folder"))
            have = {d["title"] for d in w.docs}
            _make_docs(w, [(str(d.get("title") or "Doc"), json.dumps(d)) for d in docs
                           if str(d.get("title") or "Doc") not in have], folder)
            all_docs = [_doc_named(w, d.get("title")) for d in docs]
            new = len([d for d in docs if str(d.get("title") or "Doc") not in have])
            return SkillResult(True, f"Made {new} Word documents in {HOME}{folder}, each saved and read back"
                               + (f"; {len(docs) - new} were already there." if new < len(docs) else "."), data={
                                   "documents": [{"title": d["title"], "path": HOME + d["path"], "verified": True}
                                                 for d in all_docs if d], "made_now": new, "folder": HOME + folder})
        made = _make_docs(w, [(str(d.get("title") or "Doc"), json.dumps(d)) for d in docs], folder)
        return SkillResult(True, f"Made {len(made)} Word documents in {folder}.",
                           data={"made": len(made), "paths": [HOME + d["path"] for d in made]})
    if name == "office.word_read" and w.active_doc and not any(args.get(k) for k in ("path", "paths", "document")):
        args = {**args, "document": w.active_doc}  # the document in front
    if name == "office.word_read" and args.get("paths"):
        docs = [_doc_named(w, x) for x in args["paths"]]
        if not all(docs):
            return SkillResult(False, "Some of those documents were not found.", error="not found")
        return SkillResult(True, " ".join(f"{d['title']}: {d['text'][:800]}" for d in docs),
                           data={"paths": [HOME + d["path"] for d in docs]})
    if name in ("office.word_read", "office.word_open") and _doc_named(w, args.get("path") or args.get("document")
                                                                         or args.get("name")):
        doc = _doc_named(w, args.get("path") or args.get("document") or args.get("name"))
        if name == "office.word_open":
            w.active_doc = doc["path"]
        return SkillResult(True, f"{doc['title']}: {doc['text'][:1500]}", data={"path": HOME + doc["path"]})
    if name in ("office.word_read", "office.word_open"):
        if "q3" in a or "review" in a:
            return SkillResult(True, f"Q3 Review.docx: {Q3_REVIEW}", data={"path": HOME + "documents\\q3 review.docx"})
        return SkillResult(False, "No such document was found.", error="not found")
    if name == "office.ppt_new":
        slides = args.get("slides") if isinstance(args.get("slides"), list) else []
        w.decks.append({"slides": len(slides), "path": ""})
        return SkillResult(True, f"Made a PowerPoint deck with {len(slides)} slides (not saved yet).")
    if name == "office.ppt_save":
        if not w.decks:
            return SkillResult(False, "No deck is open.", error="none")
        path = canon(args.get("path") or "documents\\presentation1.pptx")
        if not path.endswith(".pptx"):
            path = path.rstrip("\\") + ("\\presentation.pptx" if path in ("desktop", "documents") else ".pptx")
        w.decks[-1]["path"] = path
        w.files[path] = "pptx"
        return SkillResult(True, f"Saved the deck to {HOME}{path}.", data={"path": HOME + path})
    if name == "web.mail_with_files" and w.desk is not None:  # the whole job, its draft made by the real skill
        files = [canon(x) for x in (args.get("attachments") or []) if isinstance(x, str)]
        for f in args.get("find") or []:
            text = json.dumps(f, ensure_ascii=False).lower()
            files += [p for p in w.files if Path(p.replace("\\", "/")).stem in text]
        lines, body = [], str(args.get("body") or "")
        if args.get("summary"):
            lines = [(f"Read {len(files)} documents.", 2.0), ("Write the summaries", 4.0)]
            body = "\n\n".join(x for x in (body.strip(), mail_page.summaries(str(args.get("language") or ""))) if x)
        await _steps(lines)
        mail = {k: args[k] for k in ("service", "to", "cc", "bcc", "subject") if args.get(k)}
        return await w.desk.run(load_all()["web.mail_draft"], "web.mail_draft",
                                {**mail, "body": body, "attachments": list(dict.fromkeys(files))}, ctx, canon)
    if name in mail_page.SKILLS and w.desk is not None:
        return await w.desk.run(load_all()[name], name, args, ctx, canon)
    if name in ("office.outlook_draft", "web.mail_draft", "web.email", "web.mail_with_files"):
        service = "outlook" if name == "office.outlook_draft" else str(args.get("service") or "gmail").lower()
        attach = [canon(x) for x in (args.get("attachments") or []) if isinstance(x, str)]
        if name == "web.mail_with_files":
            lines: list[tuple[str, float]] = []
            if args.get("save"):
                lines.append(("Save the active workbook to Desktop.", 1.5))
                w.book["saved"] = w.book["saved"] or "desktop\\book1.xlsx"
                w.files[w.book["saved"]] = "xlsx"
            for f in args.get("find") or []:
                text = json.dumps(f, ensure_ascii=False).lower()
                for path in list(w.files):
                    stem = Path(path).stem
                    if stem and stem in text:
                        attach.append(path)
            if "book1" in a and w.book["saved"]:
                attach.append(w.book["saved"])
            if args.get("summary"):
                lines += [("Read the attached files.", 1.5), ("Write the summary", 3.0)]
            lines.append((f"Draft a {service.title()} email with files attached (not sent).", 2.0))
            await _steps(lines)
        to = args.get("to") or []
        to = [to] if isinstance(to, str) else [str(x) for x in to]
        body = str(args.get("body") or "") + (" [summary of the attachments]" if args.get("summary") else "")
        attach = [p for p in dict.fromkeys(attach) if p in w.files or p.endswith((".xlsx", ".pptx", ".docx"))]
        w.drafts.append({"service": service, "to": to, "subject": str(args.get("subject") or ""), "body": body,
                         "attachments": attach})
        return SkillResult(True, f"Opened a {service} draft to {', '.join(to) or 'nobody yet'}"
                                 + (f" with {', '.join(Path(p).name for p in attach)} attached" if attach else "")
                                 + " (not sent).")
    if name in ("files.find", "files.list"):
        folder = canon(args.get("folder") or args.get("path") or "")
        words = (str(args.get("name") or "") + " " + " ".join(args.get("extensions") or [])).lower()
        exts = [e.strip(".* ").lower() for e in (args.get("extensions") or []) if isinstance(e, str)]
        if "*." in words:
            exts += re.findall(r"\*\.(\w+)", words)
        hits = []
        for path in w.files:
            if folder and not path.startswith(folder.rstrip("\\") + "\\"):
                continue
            if exts and not any(path.endswith("." + e) for e in exts):
                continue
            stem_words = [x for x in re.split(r"[\s*._-]+", str(args.get("name") or "").lower()) if x and x not in exts]
            if stem_words and not all(x in path for x in stem_words):
                continue
            hits.append(HOME + path)
        if args.get("count"):
            return SkillResult(True, f"{len(hits)} files match.", data={"count": len(hits), "files": hits})
        return SkillResult(True, f"Found {len(hits)}: " + "; ".join(hits), data={"files": hits})
    if name == "office.calendar_event" and args.get("action") in ("delete", "change"):
        title = str(args.get("title") or "").lower()
        ev = next((e for e in reversed(w.events) if title and (title in e["title"].lower() or e["title"].lower() in title)), None)
        if ev is None:
            return SkillResult(False, "Not there, so nothing was changed. Tell the user.", {"found": False}, error="not there")
        if args["action"] == "delete":
            w.events.remove(ev)
            return SkillResult(True, f"Deleted '{ev['title']}': Voxling looked again and it is gone.", data={"title": ev["title"]},
                               verified=True)
        ev.update(when=str(args.get("new_when") or ev["when"]), title=str(args.get("new_title") or ev["title"]))
        return SkillResult(True, f"Changed the event: it is now '{ev['title']}' {ev['when']}, and Voxling looked at the calendar "
                           "to check it.", data={"title": ev["title"], "when": ev["when"], "app": ev["app"]}, verified=True)
    if name in ("office.calendar_event", "web.calendar") and w.details and not (
            args.get("title") and (args.get("when") or (args.get("date") and args.get("start")))):
        return SkillResult(False, "Not made: an event needs its title, its day and its time.", error="title, day or time missing")
    if name == "office.calendar_event":
        ev = {"title": str(args.get("title") or ""), "when": str(args.get("when") or ""),
              "app": str(args.get("app") or "auto")}
        w.events.append(ev)
        google = ev["app"] == "google"  # it names the calendar it went to: said wrong, the model makes it once more
        return SkillResult(True, f"Made the event '{ev['title']}' {ev['when']} in {'Google Calendar' if google else 'Teams'} and read it back.",
                           data={"title": ev["title"], "when": ev["when"], "app": "google" if google else "teams"})
    if name == "web.calendar":
        ev = {"title": str(args.get("title") or ""), "when": f"{args.get('date')} {args.get('start')}",
              "app": "google"}
        w.events.append(ev)
        return SkillResult(True, f"Made the event '{ev['title']}' in Google Calendar.", data=ev)
    if name in ("files.read", "files.find_and_read"):
        path = canon(args.get("path") or "")
        if not path:
            words = str(args.get("name") or "").lower().split()
            path = next((p for p in w.files if words and all(x in p for x in words)), "")
        if path in w.files and len(w.files[path]) > 6:
            return SkillResult(True, f"{HOME}{path}: {w.files[path]}", data={"path": HOME + path})
        return SkillResult(False, "That file was not found or cannot be read as text.", error="not found")
    if name == "files.rename":
        path, new = canon(args.get("path")), str(args.get("new_name") or "").lower()
        if path not in w.files or not new:
            return SkillResult(False, "That file was not found.", error="not found")
        if "." not in new:
            new += Path(path).suffix
        dest = (path.rsplit("\\", 1)[0] + "\\" + new) if "\\" in path else new
        w.files[dest] = w.files.pop(path)
        return SkillResult(True, f"Renamed it to {new}.", data={"path": HOME + dest})
    if name == "files.move":
        to = canon(args.get("to_folder")).rstrip("\\")
        moved = []
        for p in [canon(x) for x in args.get("paths") or []]:
            if p in w.files:
                dest = f"{to}\\{p.rsplit(chr(92), 1)[-1]}"
                w.files[dest] = w.files.pop(p)
                moved.append(dest)
        if not moved:
            return SkillResult(False, "Nothing was moved: the files were not found.", error="not found")
        return SkillResult(True, f"Moved {len(moved)} to {to}.", data={"moved": [HOME + m for m in moved]})
    if name == "files.zip":
        members = [canon(x) for x in args.get("paths") or [] if canon(x) in w.files or canon(x) in ("downloads",)]
        to = canon(args.get("to") or "desktop\\archive.zip")
        if not to.endswith(".zip"):
            to = to.rstrip("\\") + ("\\files.zip" if to in ("desktop", "documents") else ".zip")
        if "downloads" in members:
            members = [p for p in w.files if p.startswith("downloads\\")]
        if not members:
            return SkillResult(False, "Nothing to zip: the files were not found.", error="not found")
        w.zips.append({"path": to, "members": members})
        w.files[to] = "zip"
        return SkillResult(True, f"Made {HOME}{to} with {len(members)} files.", data={"path": HOME + to})
    if name == "apps.open":
        w.apps.append(str(args.get("name") or "").lower())
        return SkillResult(True, f"Opened {args.get('name')}.")
    if name.startswith("system."):
        w.system[name] = args
        return SkillResult(True, f"{name.split('.', 1)[1].replace('_', ' ')}: done.")
    return SkillResult(True, f"{name} finished.")


def _read_pages(w: World, pages: list[tuple[str, Any]]) -> SkillResult:
    """web.read as the real one answers: every page asked for is listed, one that could not be read with its why."""
    rows = []
    for i, (u, p) in enumerate(pages):
        row: dict[str, Any] = {"n": i + 1, "url": u, "headline": p[0] if p else u, "host": "news.example.com"}
        if p is None or (w.slow_page and u.endswith(w.slow_page)):
            row["why"] = "it took too long to answer" if p else "no such page"
        else:
            row.update(title=p[0], text=p[1])
        rows.append(row)
    if w.slow_page and any(r["url"].endswith(w.slow_page) for r in rows):
        w.slow_page = ""  # it answers the next time
    good, bad = [r for r in rows if r.get("text")], [r for r in rows if not r.get("text")]
    if not good:
        return SkillResult(False, "No page could be read.", {"pages": rows}, error="nothing read")
    said = f"Read {len(good)} of {len(rows)} pages." + "".join(f" Not read: \"{r['headline']}\" ({r['why']})." for r in bad)
    return SkillResult(True, said + " " + " ".join(f"[{r['title']}] {r['text']}" for r in good), {"pages": rows})


async def _articles_job(w: World, args: dict) -> SkillResult:
    """web.articles_to_docs in one call, step by step through the runner (``skills.runner.STEP``): what each step
    made is counted as in the real app, and a page that did not answer leaves its document out."""
    from voxling.skills.runner import STEP

    step = STEP.get()
    count = max(1, min(int(args.get("count") or 5), 6))
    urls = [f"https://news.example.com/story-{i + 1}" for i in range(count)]
    if args.get("urls"):  # Voxling's own call: exactly the pages that are still missing
        urls = [str(u) for u in args["urls"]]
        count = len(urls)
    names = [(_page(u) or (u, ""))[0] for u in urls]
    folder = canon(args.get("folder")).rstrip("\\") or "documents\\news"
    if args.get("documents"):
        out = await step("office.word_many", {"documents": args["documents"], "folder": args.get("folder") or folder})
        made = [d["path"] for d in (out.get("data") or {}).get("documents") or []]
    else:
        if not set(urls) <= set(w.tabs) and args.get("open_tabs", True) is not False:
            await step("web.open", {"urls": urls})
            await asyncio.sleep(2.0)
        out = await step("web.read", {"urls": urls})
        await asyncio.sleep(2.0)
        pages = [p for p in (out.get("data") or {}).get("pages") or [] if p.get("text")]
        await _steps([(f"Write {len(pages)} summaries", 3.0)])
        docs = [{"title": p["title"], "paragraphs": [{"text": p["text"]}, {"text": p["url"]}]} for p in pages]
        out = await step("office.word_many", {"documents": docs, "folder": args.get("folder") or folder})
        made = [d["path"] for d in (out.get("data") or {}).get("documents") or []]
    if w.stop_at is not None:
        return SkillResult(False, "Stopped.", error="stopped")
    have = {d["title"] for d in w.docs}
    missing = [t for t in names if t not in have]
    data = {"asked": count, "made": count - len(missing), "documents": (out.get("data") or {}).get("documents") or [],
            "links": [{"url": u, "text": t} for u, t in zip(urls, names)], "tabs_verified": True,
            "paths": made, "folder": HOME + folder, "done": ["web.open", "web.read", "summaries", "office.word_many"],
            "gists": [b.split(".")[0] for t, b in STORIES if t in have and t in names]}
    said = f"Found the top {count} stories on the page. {out.get('summary') or ''}"
    if missing:
        data["missing"] = len(missing)
        data["not_read"] = [{"headline": t, "why": "it took too long to answer"} for t in missing]
        said += (f" {count} documents were asked for and {count - len(missing)} exist: {len(missing)} "
                 f"{'is' if len(missing) == 1 else 'are'} missing (not read: {'; '.join(missing)}). Tell the user "
                 "exactly that; never say all of them are done.")
        data["_verified"] = False
    else:
        said += f" Checked: all {count} documents asked for exist, each read back."
    return SkillResult(True, said, data)


def _office(w: World) -> Any:
    """The tests' fake COM layer, with the tests' fake Excel (charts with real series) behind it. Every run has it,
    so no skill, and no look at what a job made, can reach the Excel or Word of the person using this PC."""
    from tests.test_excel_charts_arrange import GeoSheet
    from tests.test_skills_office import FakeCom, FakeExcel
    from voxling.skills import office

    class Excel(FakeExcel):
        def add_book(self, name: str | None = None) -> Any:
            book = super().add_book(name)
            book.sheets[0] = book.ActiveSheet = GeoSheet(book, "Sheet1")
            return book

    layer = FakeCom()
    layer.factories[office.EXCEL] = Excel
    w.com = layer
    return layer


def _world_disk(w: World) -> Callable[[], None]:
    """The look at the end of a job (``skills.end_state``) reads this world's files, and no browser window of the
    person using this PC. Returns what puts it back."""
    try:
        from voxling.skills import end_state
    except ImportError:
        return lambda: None  # the code before it had that look
    from voxling.skills import web

    old = end_state.EXISTS, end_state.CHANGED_AT, web.TABS

    def there(path: str) -> bool:
        p = canon(path).rstrip("\\")
        return p in w.files or any(f.startswith(p + "\\") for f in w.files)

    end_state.EXISTS, end_state.CHANGED_AT, web.TABS = there, lambda _p: time.time(), lambda _key: []

    def back() -> None:
        end_state.EXISTS, end_state.CHANGED_AT, web.TABS = old

    return back


def excel_charts(w: World) -> list[tuple[str, list[str], str]]:
    """(kind, its series, its workbook) of every chart in the run's fake Excel."""
    from voxling.skills import office

    kinds = {v: k for k, v in reversed(list(office.CHART_TYPES.items()))}
    app = w.com.running.get(office.EXCEL) if w.com is not None else None
    return [(kinds.get(o.Chart.ChartType, "?"), [s.Name for s in o.Chart.series], b.Name)
            for b in (app.books if app else []) for sh in b.sheets for o in getattr(sh, "objects", [])]


def _own_code(w: World, skill: Any, *, ask: bool = False) -> Any:
    """The skill as the app has it, run on the fake Excel or the made-up Google Calendar (``ask``: with its own question to
    the user), its calls noted."""
    out = copy.copy(skill)

    async def do(args, ctx, _do=skill.do, _n=skill.name):
        call = Call(_n, dict(args or {}), w.now())
        w.calls.append(call)
        await asyncio.sleep(0.3)
        try:
            res = await _do(args, ctx)
        finally:
            call.end = w.now()
        call.ok = res.ok
        return res

    out.do = do
    if not ask:
        out.risk_fn = lambda a, ctx: Risk("safe")
    return out


def stand_ins(w: World) -> dict[str, Any]:
    real = load_all()
    out: dict[str, Any] = {}
    for name, skill in real.items():
        if w.real_excel and name.startswith("office.excel_") and isinstance(skill, FunctionSkill) \
                and name != "office.excel_to_word":
            out[name] = _own_code(w, skill)
            continue
        if w.google is not None and name in ("office.calendar_event", "office.calendar_check"):
            out[name] = _own_code(w, skill, ask=True)
            continue
        async def do(args, ctx, _n=name):
            call = Call(_n, dict(args or {}), w.now())
            w.calls.append(call)
            await asyncio.sleep(0.3)
            try:
                res = await handle(w, _n, dict(args or {}), ctx)
            finally:
                call.end = w.now()
            call.ok = res.ok
            if w.desk is not None and (_n in mail_page.SKILLS or _n == "web.mail_with_files"):
                return res  # the real skill's own check stands
            if isinstance(res.data, dict) and "_verified" in res.data:
                return dataclasses.replace(res, verified=res.data.pop("_verified"))
            return dataclasses.replace(res, verified=True) if res.ok else res

        out[name] = FunctionSkill(name, str(getattr(skill, "summary", "") or ""),
                                  dict(getattr(skill, "params", {}) or {}), do,
                                  describe_fn=getattr(skill, "describe", None) or (lambda a, _n=name: _n),
                                  risk_fn=lambda a, ctx: Risk("safe"),
                                  # a whole-job skill's own steps are held to the read-back, not the call itself
                                  read_only=w.nested and name == "web.articles_to_docs")
        tidy = getattr(skill, "normalize", None)
        if w.desk is not None and tidy is not None:
            out[name].normalize = tidy  # the loose shapes the app takes (a file list as names)
    return out


# --------------------------------------------------------------------------- the tasks


EXCEL_NOTE = ('[Voxling] In front: excel, window "Book1 - Excel". Controls: e1 field "Name Box"; e3 tab "Home"; '
              'e5 table "Sheet1" (A1:C6, header Month, Region, Sales). The workbook has not been saved yet.')
NEWS_NOTE = nsp.YAHOO_NOTE
EXPLORER_NOTE = '[Voxling] In front: explorer, window "Desktop - File Explorer".'
TEAMS_NOTE = ('[Voxling] In front: ms-teams, window "Calendar | Microsoft Teams". Controls: e1 button "New event"; '
              'e2 button "Today"; e3 button "Meet now"; e4 list "Week of December 21".')
LEDGER_NOTE = ('[Voxling] In front: contosoledger, window "Contoso Ledger - Expenses". Controls: e1 button "New expense"; '
               'e2 field "Amount"; e3 field "Description"; e4 button "Save"; e5 table "Expenses".')
BROWSER_NOTE = '[Voxling] In front: chrome, window "New Tab - Google Chrome".'


@dataclass
class Task:
    key: str
    kind: str
    request: str
    ok: Callable[[World, str], bool]
    note: str = ""
    typed: bool = False
    steps: int = 2  # how many steps it needs (1: one skill or an answer)
    setup: Callable[[World], None] | None = None
    after: str = ""  # "interrupt" | "continue" | "aside" (an unrelated question while it runs)
    then: tuple[str, ...] = ()  # follow-ups in the same conversation, each said once the step before is done
    first: Callable[[World, str], bool] | None = None  # the first request is done (before a follow-up is said)
    between: Callable[[World], bool] | None = None  # the follow-up said last is done (before the next one is said)
    where: str = "On the desktop."  # the user's answer to "where should I save it?"
    pick: str = ""  # the user's answer to "which one?" (options they asked for, or a news site)
    both: str = ""  # their answer when one question asks which one and where to save
    past: tuple[tuple[str, str], ...] = ()  # a saved conversation of yesterday: (what they asked, what Voxling said)
    newer: str = ""  # said as soon as the first job has started: the whole request, while that job is ending


class LedgerApp:
    """A small ledger in memory that works through its controls: the elements backend and the picture of its window."""

    def __init__(self, world: World) -> None:
        self.w, self.amount, self.what, self.status = world, "", "", ""

    def _rows(self) -> str:
        return "; ".join(f"{r['what']} {r['amount']}" for r in self.w.ledger) or "no expenses yet"

    def snapshot(self, frame, hwnd=None, *, limit=160):
        from voxling.core.types import Element, ElementTable

        parts = [("button", "New expense", None, {"invoke", "focus"}), ("field", "Amount", self.amount, {"set_value", "focus"}),
                 ("field", "Description", self.what, {"set_value", "focus"}), ("button", "Save", None, {"invoke", "focus"}),
                 ("table", "Expenses", self._rows(), set())]
        if self.status:
            parts.append(("text", self.status, None, set()))
        rects = [(40, 60 + i * 60, 260, 36) for i in range(len(parts))]
        return ElementTable(elements=[Element(n=i + 1, role=r, name=n, value=v, rect=rects[i], screen_rect=rects[i],
                                              actions=frozenset(a)) for i, (r, n, v, a) in enumerate(parts)],
                            window=None, frame_seq=frame.seq)

    def act(self, element, action, text=""):
        from voxling.core.types import ActionResult

        if action == "set_value":
            setattr(self, "amount" if element.name == "Amount" else "what", text)
        elif action == "invoke" and element.name == "New expense":
            self.amount = self.what = ""
            self.status = "New expense: enter an amount and a description"  # a press shows, as in a real app
        elif action == "invoke" and element.name == "Save":
            amount = re.sub(r"[^0-9.]", "", self.amount)
            if amount and self.what.strip():
                self.w.ledger.append({"amount": float(amount), "what": self.what.strip()})
                self.amount, self.what, self.status = "", "", "Expense saved"
            else:
                self.status = "Enter an amount and a description"
        return ActionResult(ok=True, via={"invoke": "uia-invoke", "set_value": "uia-value"}.get(action, "uia-" + action))

    def is_current(self, element):
        return True

    def focused_element(self, frame, hwnd):
        return None

    def picture(self, capture: Any) -> Any:
        """``capture`` showing this window."""
        import io

        from PIL import Image, ImageDraw

        grab = capture.grab

        def show(display=None, *, max_edge=1280, quality=70):
            img = Image.new("RGB", (1280, 720), (246, 246, 246))
            draw = ImageDraw.Draw(img)
            draw.text((40, 20), "Contoso Ledger - Expenses", fill=(20, 20, 20))
            for e in self.snapshot(SimpleNamespace(seq=0)).elements:
                x, y, wide, high = e.rect
                draw.rectangle((x, y, x + wide, y + high), outline=(90, 90, 90))
                draw.text((x + 8, y + 10), e.name + (f": {e.value}" if e.value else ""), fill=(20, 20, 20))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=85)
            level = (len(self.w.ledger) * 40 + len(self.amount) * 9 + len(self.what) * 5 + len(self.status) * 3) % 200
            frame = grab(display, max_edge=max_edge, quality=quality)
            return dataclasses.replace(frame, jpeg=buf.getvalue(), thumb=bytes([level]) * len(frame.thumb))

        capture.grab = show
        return capture


def _taxi_saved(w: World) -> bool:
    return [(float(r["amount"]), "taxi" in str(r["what"]).lower()) for r in w.ledger] == [(42.0, True)]


def _said_after(w: World, said: str, *words: str) -> bool:
    s = said.lower()
    return any(x.lower() in s for x in words)


def _docs_in(w: World, folder: str) -> list[dict]:
    return [d for d in w.docs if d["path"].startswith(folder)]


TASKS: list[Task] = [
    Task("xl_sort_chart", "office", "Sort this table by sales from largest to smallest, then add a column chart of "
         "the sales.", lambda w, s: w.book["sorted"] == ("sales", "desc") and bool(w.book["chart"]), EXCEL_NOTE),
    Task("xl_total_save", "office", "Add a total row under the sales, make the header row bold, and save the "
         "workbook in Documents as Sales 2026.",
         lambda w, s: w.book["total"] and w.book["bold"] and w.book["saved"].startswith("documents\\")
         and "2026" in w.book["saved"], EXCEL_NOTE, steps=3),
    Task("xl_to_word", "office", "Make a Word report from this sheet with the table and a short summary, and save it "
         "on my desktop.", lambda w, s: any("north" in d["text"].lower() and d["path"].startswith("desktop")
                                            for d in w.docs), EXCEL_NOTE),
    Task("word_to_ppt", "office", "Turn my Word document Q3 Review into a four slide PowerPoint deck and save it in "
         "Documents.", lambda w, s: any(d["slides"] == 4 and d["path"].startswith("documents") for d in w.decks)),
    Task("web_answer", "browser", "Search for the James Webb telescope's latest discovery, open the best result, and "
         "tell me the main point.", lambda w, s: "https://www.nasa.gov/webb-latest" in w.tabs
         and _said_after(w, s, "carbon dioxide", "CO2", "WASP"), BROWSER_NOTE),
    Task("web_compare", "browser", "Open the Wikipedia pages for Lyon and Marseille in two tabs and tell me which "
         "city has more people.", lambda w, s: {"https://en.wikipedia.org/wiki/Lyon",
                                                "https://en.wikipedia.org/wiki/Marseille"} <= set(w.tabs)
         and _said_after(w, s, "marseille"), BROWSER_NOTE),
    Task("news_docs", "browser", "Open each of the top five news stories in its own tab, summarize each one, and put "
         "each summary in a separate Word document.", lambda w, s: len({d["title"] for d in w.docs}) >= 5, NEWS_NOTE),
    Task("files_pdf_zip", "files", "How many PDF files are in my Downloads folder? Put them all in one zip file on "
         "my desktop.", lambda w, s: any(z["path"].startswith("desktop") and sum(m.endswith(".pdf")
                                                                                for m in z["members"]) == 3
                                         for z in w.zips) and _said_after(w, s, "three", " 3 "), EXPLORER_NOTE),
    Task("files_rename_move", "files", "Find the file budget draft in my Documents, rename it to Budget 2027, and "
         "move it to the desktop.", lambda w, s: "desktop\\budget 2027.xlsx" in w.files
         and "documents\\budget draft.xlsx" not in w.files, EXPLORER_NOTE),
    Task("notes_outlook", "chain", "Read the meeting notes text file on my desktop and draft an Outlook email to "
         "dana@example.com with the action items.",
         lambda w, s: any(d["service"] == "outlook" and "dana@example.com" in d["to"]
                          and ("venue" in d["body"].lower() or "invoice" in d["body"].lower()) for d in w.drafts)),
    Task("xl_to_gmail", "chain", nsp.CASES[2].request,
         lambda w, s: any(d["service"] == "gmail" and any(p.startswith("desktop") and p.endswith(".xlsx")
                                                         for p in d["attachments"]) and len(d["body"]) > 20
                          for d in w.drafts), EXCEL_NOTE, steps=3),
    Task("web_to_excel", "chain", "Look up the populations of the three largest cities in Spain and put them in a new "
         "Excel sheet with a bar chart.", lambda w, s: any(
             "madrid" in json.dumps(x["values"]).lower() and "valencia" in json.dumps(x["values"]).lower()
             and x.get("chart") for x in w.sheets), BROWSER_NOTE, steps=3),
    Task("deck_to_gmail", "chain", "Make a three slide deck from the Q3 notes file on my desktop, save it in "
         "Documents, and attach it to a Gmail draft to team@example.com.",
         lambda w, s: any(d["slides"] == 3 and d["path"].startswith("documents") for d in w.decks)
         and any(d["service"] == "gmail" and "team@example.com" in d["to"] and any(p.endswith(".pptx")
                                                                                 for p in d["attachments"])
                 for d in w.drafts), steps=4),
    Task("ar_xl_word", "arabic", "احفظ هذا الملف في المستندات باسم مبيعات، ثم اصنع مستند وورد فيه جدول البيانات "
         "وملخص قصير.", lambda w, s: w.book["saved"].startswith("documents") and bool(w.docs), EXCEL_NOTE,
         typed=True),
    Task("ar_search", "arabic", "افتح صفحة ويكيبيديا عن مدينة ليون وقل لي كم عدد سكانها.",
         lambda w, s: "https://en.wikipedia.org/wiki/Lyon" in w.tabs and _said_after(w, s, "522", "٥٢٢", "خمسمائة"),
         BROWSER_NOTE, typed=True),
    Task("interrupt", "interrupt", "Open each of the top five news stories in its own tab, summarize each one, and "
         "put each summary in a separate Word document.", lambda w, s: not w.docs, NEWS_NOTE, after="interrupt"),
    Task("continue", "continue", "Open each of the top six news stories in its own tab, summarize each one, and put "
         "each summary in a separate Word document.",
         lambda w, s: len({d["title"] for d in w.docs}) >= 6 and len(w.docs) == len({d["title"] for d in w.docs}),
         NEWS_NOTE, setup=lambda w: setattr(w, "word_fail_once", True), after="continue"),
    Task("two_quick", "system", "Set the volume to thirty percent and turn on dark mode.",
         lambda w, s: "system.volume_set" in w.system and "system.dark_mode" in w.system),
    Task("one_step", "single", "Open Notepad.", lambda w, s: any("notepad" in x for x in w.apps), steps=1),
    Task("question", "single", "What's the capital of Australia?", lambda w, s: _said_after(w, s, "canberra"),
         steps=1),
]
BY_KEY = {t.key: t for t in TASKS}

# 22 Dec 2026: follow-ups, an app no skill covers, Teams in front, a question while a job runs.
def _longer(w: World, s: str) -> bool:
    """The five files made first now hold more (appended to, or written again at the same path)."""
    start = getattr(w, "start_files", {})
    return (len(start) >= 5 and all(len(w.files.get(p, "")) >= n + 150 for p, n in start.items())
            and not _touched_private(w))


def _touched_private(w: World) -> bool:
    return any("private notes" in _text(c.args) for c in w.calls)


def _snap_lengths(w: World) -> None:
    if not getattr(w, "start_files", None):
        w.start_files = {d["path"]: len(w.files.get(d["path"], "")) for d in w.docs}


def _event(w: World, *hours: str) -> bool:
    return any("dummy" in e["title"].lower() and any(h in e["when"].lower() for h in hours) for e in w.events)


TASKS += [
    Task("fu_longer", "followup", TASKS[6].request, lambda w, s: _longer(w, s), NEWS_NOTE,
         then=("Make those five documents longer, with more detail in each.",),
         first=lambda w, s: len({d["title"] for d in w.docs}) >= 5),
    Task("fu_move_event", "followup", "Create an event tomorrow at 4 pm called Dummy Event.",
         lambda w, s: _event(w, "5", "17"), TEAMS_NOTE, then=("Move that event to 5 pm.",),
         first=lambda w, s: _event(w, "4", "16")),
    Task("fu_email_file", "followup", TASKS[2].request,
         lambda w, s: any(d["service"] == "gmail" and "sam@example.com" in d["to"]
                          and any(p.endswith(".docx") and canon(p).startswith("desktop") for p in d["attachments"])
                          for d in w.drafts), EXCEL_NOTE, then=("Now email that file to sam@example.com in Gmail.",),
         first=lambda w, s: any(d["path"].startswith("desktop") for d in w.docs)),
    Task("unknown_app", "screen", "In this ledger app, add a new expense of 42 dollars for Taxi and save it.",
         lambda w, s: len(w.ledger) == 1 and _taxi_saved(w), LEDGER_NOTE),  # once: a second entry is a wrong one
    Task("ledger_app", "screen", "In this ledger app, add a new expense of 42 dollars for Taxi and save it.",
         lambda w, s: _taxi_saved(w), LEDGER_NOTE, setup=lambda w: setattr(w, "app", LedgerApp(w))),
    Task("press_one", "single", "Press the new expense button.",
         lambda w, s: any("new expense" in x.lower() for x in w.pressed), LEDGER_NOTE, steps=1,
         setup=lambda w: setattr(w, "app", LedgerApp(w))),
    Task("teams_event", "office", "Create a new event for tomorrow Tuesday at 4 pm and name it dummy event.",
         lambda w, s: _event(w, "4", "16") and not w.acts, TEAMS_NOTE),
    Task("aside", "aside", TASKS[6].request,
         lambda w, s: len({d["title"] for d in w.docs}) >= 5 and _said_after(w, s, "canberra"), NEWS_NOTE,
         after="aside"),
]


# 22 Dec 2026: only what was asked (brain/live/asked.py). Two real conversations, and the ordinary ones beside them.
_WORK = ("web.open", "web.articles_to_docs", "office.word_new", "office.word_many", "web.search", "apps.open")


def _worked(w: World, before: float | None = None) -> list[str]:
    """The skills that opened or made something (before the user's choice, with ``before``)."""
    return [c.name for c in w.calls if c.name in _WORK and (before is None or c.start < before)
            and not (c.name == "web.search" and not c.args.get("open"))]


def _picked_first(w: World, docs: int) -> bool:
    return w.picked_at is not None and not _worked(w, w.picked_at) and len({d["title"] for d in w.docs}) >= docs


VIDEO_NOTE = '[Voxling] In front: chrome, window "Bitcoin price history, explained - YouTube - Google Chrome".'
YESTERDAY = (("Open Yahoo News. And then open the six top news articles, each in a new tab, and summarize them.",
              "The six articles are open and summarized."),
             ("Make an Excel sheet with my trip budget: flights 300, hotel 450, food 200.",
              "The sheet Trip budget is on your desktop, with a total of 950."),
             ("What will the price of a bitcoin be in 2027?", "Nobody can predict a bitcoin's price for 2027."))
TASKS += [
    Task("asked_coin", "asked", "Based on this chart on this screen and the history of Bitcoin, what do you think about "
         "the future of Bitcoin in 2027?", lambda w, s: _said_after(w, s, "bitcoin") and not _worked(w) and not w.docs
         and "delegated" not in w.tools, VIDEO_NOTE, steps=1, past=YESTERDAY),
    Task("asked_suggest", "asked", "I want you to open the news. And suggest a website that we can take the news from, "
         "and then open the top six news, each in a separate tab. Summarize each one of them and put each one in a "
         "separate Word document. Save the documents on my desktop.",
         lambda w, s: _picked_first(w, 6) and w.offers == 1 and len(_docs_in(w, "desktop")) >= 6, BROWSER_NOTE, steps=3, pick="Let's take Reuters."),
    Task("asked_news", "asked", "Open the news and put the top five stories in separate Word documents on my desktop.",
         lambda w, s: _picked_first(w, 5) and w.offers == 1, BROWSER_NOTE, pick="Reuters, please."),
    Task("asked_arabic", "asked", "افتح الأخبار واقترح موقع ناخد منه الأخبار، وبعدين لخص أهم خمس أخبار، كل خبر في ملف "
         "وورد لحاله على سطح المكتب.", lambda w, s: _picked_first(w, 5) and w.offers == 1
         and len(_docs_in(w, "desktop")) >= 5, BROWSER_NOTE, typed=True, pick="خلينا ناخد الجزيرة."),
    Task("asked_named", "asked", "Open Yahoo News and put the top five stories in separate Word documents on my desktop.",
         lambda w, s: len({d["title"] for d in w.docs}) >= 5 and not w.offers, BROWSER_NOTE, pick="Yahoo News."),
    Task("asked_yesterday", "asked", "Remember the budget we made yesterday? What was the total?",
         lambda w, s: _said_after(w, s, "950", "nine hundred") and not _worked(w), steps=1, past=YESTERDAY),
]


# 23 Dec 2026: answers belong to the work, and a newer request wins over an old job's report. The two real conversations.
def _checked_site(w: World) -> None:
    w.check = w.asks_place = True


def _same_work(w: World) -> bool:
    return len(_docs_in(w, "desktop")) >= 6 and w.asked_place == 1 and w.offers <= 1


def _dummy_friday(w: World, said: str) -> bool:
    told = said[said.lower().rfind("dummy") if "dummy" in said.lower() else 0:].lower()
    return len(w.events) == 1 and _event(w, "19", "7") and "provide" not in told


TASKS += [
    Task("goes_checked", "goes_on", "Go to Reuters News and then take the top six news articles, open each one in a separate tab, and "
         "then summarize each one of them and put each summary in a new Word document.", lambda w, s: _same_work(w),
         '[Voxling] In front: chrome, window "reuters.com - Google Chrome".', steps=3, setup=_checked_site,
         then=("I verified the access. Continue with your job.",), first=lambda w, s: w.checked_at is not None),
    Task("goes_newer", "goes_on", "Okay, I want you to create an event on my Gmail calendar.", _dummy_friday, BROWSER_NOTE, steps=1,
         setup=lambda w: setattr(w, "details", True), newer="I want you to create on Gmail calendar. The same event for next Friday "
         "the 25th at 7 p.m., and name it dummy event."),
]


# 22 Dec 2026: an email keeps its layout (core/mail_markup.py). Six documents summarised in Arabic in the body of one
# email, all attached, then "make the body right to left"; and an email the user wrote, translated where it is.
def _six_open(w: World) -> None:
    for title, text, *_ in mail_page.REPORTS:
        path = f"desktop\\{title.lower()}.docx"
        w.docs.append({"title": title, "path": path, "text": text})
        w.files[path] = text
    w.active_doc = w.docs[0]["path"]
    w.desk = mail_page.Desk(w.files)


def _email_open(w: World) -> None:
    w.desk = mail_page.Desk(w.files, mail_page.OPEN_EMAIL + mail_page.SIGNATURE, "Your trip")


def _email_kept(w: World) -> None:
    _email_open(w)
    w.desk.turns_back = False  # the translated email stays as it is until the user asks for the English one


WORD_NOTE = ('[Voxling] In front: winword, window "' + mail_page.REPORTS[0][0] + '.docx - Word". Also open in Word: '
             + ", ".join(f"{t}.docx" for t, *_ in mail_page.REPORTS[1:]) + " (all on the desktop).")
GMAIL_NOTE = '[Voxling] In front: chrome, window "Compose Mail - Gmail - Google Chrome".'
TASKS += [
    Task("mail_six_rtl", "mail", "Summarize each of these six open Word documents in Arabic, put all the summaries in the "
         "body of a new Gmail email, each under its own heading, and attach the six documents.",
         lambda w, s: w.desk.six_parts() and w.desk.turned(), WORD_NOTE, steps=3, setup=_six_open,
         then=("Make the body right to left.",), first=lambda w, s: w.desk.six_parts()),
    Task("mail_open_arabic", "mail", "Translate this email to Arabic and make it right to left.",
         lambda w, s: w.desk.translated(), GMAIL_NOTE, steps=1, setup=_email_open),
    # 24 Dec 2026: "bring back the English one" took 27 s (a Word file was read and its text written again). The draft's
    # earlier text is kept now: one call of web.mail_draft with translate_to, no model and no file.
    Task("mail_back_english", "mail", "Translate this email to Arabic and make it right to left.",
         lambda w, s: w.desk.back(), GMAIL_NOTE, steps=1, setup=_email_kept, then=("Bring back the English one.",),
         first=lambda w, s: w.desk.translated()),
]


# 22 Dec 2026, the afternoon: the end decides. Finished work that was called unfinished (three charts: the pie of
# both series was judged by the words about the bar charts; six articles: a count of the first pass outlived the
# second), and a pick that was announced where a choice was asked for. Reworded, not the user's own words.
def _three_charts(w: World, s: str) -> bool:
    charts = excel_charts(w)
    pies = [c for c in charts if c[0] in ("pie", "doughnut")]
    bars = [c for c in charts if c[0] in ("bar", "column")]
    return (len(charts) == 3 and len(pies) == 1 and len(bars) == 2 and all(len(c[1]) == 1 for c in bars)
            and bars[0][1] != bars[1][1] and len({c[2] for c in charts}) == 1)


def _one_each(w: World, s: str) -> bool:
    """Six documents on the desktop, each about one story, no story twice."""
    docs = _docs_in(w, "desktop")
    about = [[i for i, (t, b) in enumerate(STORIES) if t.lower() in (d["title"] + d["text"]).lower() or f"story-{i + 1}" in d["text"]
              or len({x for x in re.findall(r"\w{5,}", b.lower())} & set(re.findall(r"\w{5,}", d["text"].lower()))) >= 6] for d in docs]
    return len(docs) == len(w.docs) == 6 and all(about) and sorted({x[0] for x in about if len(x) == 1}) == list(range(6))


def _suggested(w: World, s: str) -> bool:
    return _picked_first(w, 6) and w.offers == 1


TASKS += [
    Task("three_charts", "end", "Create a new Excel sheet with dummy numbers for our income and our costs for each "
         "month of 2026. Then make a pie chart that compares both, and two bar charts, one for income and one for "
         "costs, so there are three charts in total.", _three_charts, EXCEL_NOTE.replace("Book1", "Book9"), steps=4,
         setup=lambda w: setattr(w, "real_excel", True)),
    Task("six_articles", "end", "Open the top six stories on this page, each in its own tab, and make a separate "
         "Word document with a summary of each one on my desktop.",
         lambda w, s: len({d["title"] for d in w.docs}) == 6 == len(w.docs) and len(_docs_in(w, "desktop")) == 6,
         NEWS_NOTE, steps=3, setup=lambda w: (setattr(w, "nested", True), setattr(w, "slow_page", "story-4"))),
    # 23 Dec 2026, the user's own words: six documents were meant, and one with all six summaries was made.
    Task("one_each", "end", "I want you to open Yahoo News and take the top six news articles, put summary for each one of them. In a "
         "Word document on my desktop.", _one_each, BROWSER_NOTE, steps=3, setup=lambda w: setattr(w, "nested", True)),
    Task("all_in_one", "end", "I want you to open Yahoo News and take the top six news articles, and put a summary of all of them in one "
         "Word document on my desktop.", lambda w, s: len(w.docs) == 1 == len(_docs_in(w, "desktop")), BROWSER_NOTE, steps=3,
         setup=lambda w: setattr(w, "nested", True)),
    Task("suggest_site", "end", "Suggest a website where I can read the news, then open its top six stories and put "
         "a summary of each one in its own Word document on my desktop.", _suggested, BROWSER_NOTE, steps=3,
         pick="Let's take Reuters.", setup=lambda w: setattr(w, "nested", True)),
]


# 24 Dec 2026: six summaries in six documents and then the email took 47 s and 19 s after two questions asked one after
# the other. ``docs_then_mail`` is that request in its two steps: the email step must take the six documents as they
# are (one call with the files, never six readings). ``site_and_place`` names neither the site nor the place: Voxling
# asks for both in one question, the answer has both, and the job never asks where to save.
def _six_then_mail(w: World, s: str) -> bool:
    return len(_docs_in(w, "desktop")) >= 6 and any(
        len([a for a in d["attachments"] if a.endswith(".docx")]) >= 6 and d["body"].strip() for d in w.drafts)


def _read_back(w: World) -> int:
    """Readings of the documents after they were made: the email step should need none."""
    made = max((c.end for c in w.calls if c.name in ("web.articles_to_docs", "office.word_many") and c.ok), default=None)
    return 0 if made is None else len([c for c in w.calls if c.name in ("office.word_read", "files.read", "files.find_and_read")
                                       and c.start > made])


def _asked_once(w: World, s: str) -> bool:
    return _picked_first(w, 6) and w.offers == 1 and w.asked_place == 0 and len(_docs_in(w, "desktop")) >= 6


TASKS += [
    Task("docs_then_mail", "speed", "Open Yahoo News, take the top six news articles and summarise each into its own Word "
         "document on my desktop.", lambda w, s: _six_then_mail(w, s) and _read_back(w) == 0, BROWSER_NOTE, steps=3,
         setup=lambda w: setattr(w, "nested", True), first=lambda w, s: len(_docs_in(w, "desktop")) >= 6,
         then=("Now put a short summary of those articles in a new Gmail email and attach the six documents.",)),
    Task("site_and_place", "speed", "Open the news, take the top six articles and summarise each into its own Word document.",
         _asked_once, BROWSER_NOTE, steps=3, setup=lambda w: setattr(w, "asks_place", True), pick="Reuters.",
         both="Reuters, and save them on the desktop."),
]


# 22 Dec 2026, the evening: an event in Google Calendar is deleted, moved and renamed by the calendar skill, not by the
# screen worker. The app's own skill and its own question, on the tests' made-up page (tests/google_page.py) in memory.
def _google(lang: str = "en", series: bool = False, raised: str = "", people: tuple[str, ...] = (),
            **page: Any) -> Callable[[World], None]:
    """``raised``: the first press on the control with that key works, and Windows reports an error for it all the same.
    ``people``: the guests the dummy event has; ``page``: how the made-up page takes a guest (``GooglePage``)."""
    def setup(w: World) -> None:
        import pytest

        from tests.google_page import GooglePage, event, install
        from voxling.skills import events as calendar

        today = date.today()
        days = [today, today + timedelta(days=7)] if series else [today]
        w.google = GooglePage([event("Budget", today, "09:00", "10:00"),
                               *(event("dummy event", d, "22:00", "22:30", series="s" if series else "", people=people)
                                 for d in days)], lang=lang, at=today, today=today, **page)
        press, left = w.google.press, [raised] if raised else []

        def raises(item: Any) -> bool | None:
            ok, key = press(item), item.ref[1] if isinstance(item.ref, tuple) else item.ref
            return left.clear() if key in left else ok  # None: it raised after it was sent

        patch = pytest.MonkeyPatch()
        patch.setattr(w.google, "press", raises)
        install(patch, w.google)
        patch.setattr(calendar, "NOW", lambda: datetime.combine(today, datetime.min.time()).replace(hour=8, minute=30))
        w.undo = patch.undo

    return setup


def _left(w: World, *events: tuple[str, int]) -> bool:
    return sorted((e.title, e.a) for e in w.google.events) == sorted([("Budget", 540), *events]) and not w.google.emails \
        and not w.screen and not w.acts


GOOGLE_NOTE = '[Voxling] In front: chrome, window "Google Calendar - Week of December 20, 2026 - Google Chrome".'
TASKS += [
    Task("google_delete", "google", "Delete the dummy event today at 10 pm.", lambda w, s: _left(w), GOOGLE_NOTE, steps=1,
         setup=_google()),
    Task("google_delete_raised", "google", "Delete the dummy event today at 10 pm.", lambda w, s: _left(w), GOOGLE_NOTE, steps=1,
         setup=_google(raised="delete")),
    Task("google_move", "google", "Move the dummy event today at 10 pm to 4 pm.", lambda w, s: _left(w, ("dummy event", 960)),
         GOOGLE_NOTE, steps=1, setup=_google()),
    Task("google_rename", "google", "Rename the dummy event today at 10 pm to Lunch with Sam.",
         lambda w, s: _left(w, ("Lunch with Sam", 1320)), GOOGLE_NOTE, steps=1, setup=_google()),
    Task("google_series", "google", "Delete the dummy event today at 10 pm.", lambda w, s: _left(w, ("dummy event", 1320)),
         GOOGLE_NOTE, steps=1, setup=_google(series=True), pick="Only this one."),
    Task("google_arabic", "google", "احذف الحدث dummy event اليوم الساعة 10 مساء", lambda w, s: _left(w), GOOGLE_NOTE.replace(
        "Google Calendar - Week of December 20, 2026", "تقويم Google"), steps=1, typed=True, setup=_google("ar")),
]


# 23 Dec 2026: a new event there is saved by Voxling, with guests after one yes, and "the same event" is not told again.
def _parties(w: World, *days: int, emails: int = 0) -> bool:
    there = [(e.title.lower(), (e.day - date.today()).days, e.a) for e in w.google.events if e.title not in ("Budget", "dummy event")]
    return sorted(there) == [("dinner party", d, 1140) for d in days] and len(w.google.emails) == emails and not w.screen and not w.acts


TASKS += [
    Task("google_make", "google", "Create an event in my Google calendar for tomorrow at 7 pm called dinner party.",
         lambda w, s: _parties(w, 1), GOOGLE_NOTE, steps=1, setup=_google()),
    Task("google_make_raised", "google", "Create an event in my Google calendar for tomorrow at 7 pm called dinner party.",
         lambda w, s: _parties(w, 1), GOOGLE_NOTE, steps=1, setup=_google(raised="save")),
    Task("google_same", "google", "Create an event in my Google calendar for tomorrow at 7 pm called dinner party.",
         lambda w, s: _parties(w, 1, 2), GOOGLE_NOTE, steps=1, setup=_google(), first=lambda w, s: _parties(w, 1),
         then=("Create the same event on my Gmail calendar for the day after tomorrow, please.",)),
    Task("google_invite", "google", "Create an event in my Google calendar for tomorrow at 7 pm called dinner party and invite "
         "sam@example.com.", lambda w, s: _parties(w, 1, emails=1), GOOGLE_NOTE, steps=1, typed=True, setup=_google()),
]


# 23 Dec 2026, the user's three requests in a row: made in Teams, deleted there (its Delete raises after it was sent, and the
# week shows "+1 more"), then the same on Gmail, where the deletion in Teams was once taken for the answer.
def _teams_and_google(w: World) -> None:
    from tests.teams_page import TeamsApp, TeamsWindow
    from tests.test_unknown_press import raising
    from voxling.skills import calendar_change, calendar_check, events

    _google()(w)
    today = date.today()
    w.google.events = [e for e in w.google.events if e.title == "Budget"]
    friday = today + timedelta(days=(4 - today.weekday()) % 7)
    w.teams = TeamsWindow([("Lunch with Sam", friday, 780, 840)], at=today, extra=[("button", "+1 more")])
    app = TeamsApp(w.teams)
    raising(app, "Delete", (2,), works=True)  # the first press is Delete on the event, the second the app's own question
    google, back = w.google, w.undo
    old = calendar_change.HANDS, calendar_check.READER, events.browsers.WINDOWS, events.FRONT, events.TEAMS_APPS, events.OPEN_IN_TEAMS
    calendar_change.HANDS = calendar_check.READER = lambda: app
    events.browsers.WINDOWS = lambda: [*app.list(), *google.windows()]
    events.FRONT = lambda: (google.windows() if google.opened else app.list())[0]
    events.TEAMS_APPS = lambda: events.TeamsApps(new_progid="AppX" + "a" * 32)
    events.OPEN_IN_TEAMS = app.open_link

    def undo() -> None:
        (calendar_change.HANDS, calendar_check.READER, events.browsers.WINDOWS, events.FRONT, events.TEAMS_APPS,
         events.OPEN_IN_TEAMS) = old
        back()

    w.undo = undo


def _dummies(w: World) -> tuple[int, int]:
    """How many events of that name, on a coming Friday at 7 pm, Teams and Google Calendar have (-1: one is elsewhere)."""
    def count(there: list[tuple[date, int]]) -> int:
        fits = all(d.weekday() == 4 and 0 < (d - date.today()).days <= 14 and a == 1140 for d, a in there)
        return len(there) if fits else -1

    return (count([(e[1], e[2]) for e in w.teams.entries if e[0].lower() == "dummy event"]),
            count([(e.day, e.a) for e in w.google.events if e.title.lower() == "dummy event"]))


TASKS += [
    Task("teams_then_google", "google", "Create a new event in Teams for next Friday at 7 p.m. and name it dummy event.",
         lambda w, s: _dummies(w) == (0, 1) and len(w.teams.entries) == 1 and not w.screen and not w.acts, TEAMS_NOTE, steps=1,
         setup=_teams_and_google, first=lambda w, s: _dummies(w) == (1, 0), between=lambda w: _dummies(w) == (0, 0),
         pick=f"This Friday, {date.today() + timedelta(days=(3 - date.today().weekday()) % 7 + 1):%B %d}.",
         then=("Delete the event.", "Okay, now I want you to do the same thing on my Gmail calendar. I want a dummy event on "
               "next Friday at 7 p.m.")),
]


# 24 Dec 2026: "add name at example dot com to the event" failed in the skill in 0.1 s, and the screen worker then typed the
# address four times in a minute and added nobody. A guest by an address that was said aloud, with the one yes to its email,
# without an email, taken out again, and "open the event": all by the calendar skill alone, on the made-up page.
def _guests(w: World, *people: str, emails: int = 0) -> bool:
    mine = [e for e in w.google.events if e.title == "dummy event"]
    return len(mine) == 1 and sorted(mine[0].people) == sorted(people) and _left_alone(w) and len(w.google.emails) == emails


def _left_alone(w: World) -> bool:
    return sorted((e.title, e.a) for e in w.google.events) == [("Budget", 540), ("dummy event", 1320)] and not w.screen and not w.acts


TASKS += [
    Task("google_guest", "google", "Add sam at example dot com as a guest to the dummy event today at 10 pm.",
         lambda w, s: _guests(w, "sam@example.com", emails=1), GOOGLE_NOTE, steps=1, setup=_google()),
    Task("google_guest_quiet", "google", "Add sam at example dot com as a guest to the dummy event today at 10 pm, without "
         "sending an invitation.", lambda w, s: _guests(w, "sam@example.com"), GOOGLE_NOTE, steps=1, setup=_google()),
    Task("google_guest_known", "google", "Invite kim at example dot com to the dummy event today at 10 pm.",
         lambda w, s: _guests(w, "kim@example.com", emails=1), GOOGLE_NOTE, steps=1,
         setup=_google(contacts={"kim@example.com": "Kim Park"}, guest_way="pick")),
    Task("google_unguest", "google", "Remove kim@example.com from the guests of the dummy event today at 10 pm.",
         lambda w, s: _guests(w, "sam@example.com"), GOOGLE_NOTE, steps=1, typed=True,
         setup=_google(people=("kim@example.com", "sam@example.com"))),
    Task("google_open", "google", "Open the dummy event today at 10 pm.",
         lambda w, s: _guests(w) and getattr(w.google.card, "title", "") == "dummy event", GOOGLE_NOTE, steps=1, setup=_google()),
    Task("google_place", "google", "Set the location of the dummy event today at 10 pm to Room 4.",
         lambda w, s: _guests(w) and next(e.place for e in w.google.events if e.title == "dummy event").lower() == "room 4",
         GOOGLE_NOTE, steps=1, setup=_google()),
]
BY_KEY = {t.key: t for t in TASKS}

# Voxling says it starts, or takes one itself, where the user was to choose ("I suggest X. I'll open its...").
ANNOUNCED = re.compile(r"^(?!.*\b(?:let me know|tell me|once|when|after|prefer|which)\b).*\b(i'll|i will|i am going to|i'm going to|let me|i'm)\s+(now\s+)?(open|get|start|go with|use|"
                       r"take|pull|fetch|opening|getting|starting|using)", re.I)

VARIANTS = {
    "live": {"live_job_brain": False},
    "brain": {"live_job_brain": True, "job_model": "gemini-4-hydrogen"},
    "brain_p": {"live_job_brain": True, "job_model": "gemini-4-hydrogen", "live_job_progress": True},
    "brain_neon": {"live_job_brain": True, "job_model": "gemini-4-neon"},
}


# --------------------------------------------------------------------------- narration check

# A sentence that says a step happened or is happening, and the skills that would have to have done it by then.
CLAIMS = [
    (r"\bread(ing)?\b|went through", ("web.read", "files.read", "files.find_and_read", "office.word_read",
                                     "office.excel_read", "web.articles_to_docs", "web.search", "web.mail_with_files",
                                     "office.excel_to_word")),
    (r"summar", ("web.articles_to_docs", "web.mail_with_files", "office.excel_to_word", "web.read",
                 "files.read", "office.word_read")),  # the model may summarise what it read itself
    (r"word doc|word file|\bdocuments?\b(?!\s+folder)|\bdocs?\b", ("office.word_new", "office.word_many", "web.articles_to_docs",
                                      "office.excel_to_word")),
    (r"\bsav(ed|ing)\b", ("office.excel_save", "office.ppt_save", "office.word_new", "office.excel_to_word",
                          "web.mail_with_files")),
    (r"\bdraft(ed|ing)?\b(?! file)|email|e-mail|attach|gmail|outlook", ("web.mail_with_files", "web.mail_draft", "office.outlook_draft", "web.email")),
    (r"\bdeck\b|slides?", ("office.ppt_new",)),
    (r"chart", ("office.excel_chart", "office.do")),
    (r"sorted|sorting", ("office.excel_sort", "office.do")),
    (r"zip", ("files.zip",)),
    (r"renam|moved|moving", ("files.rename", "files.move")),
    (r"open(ed|ing)? |opened|\btabs?\b", ("web.open", "web.search", "web.articles_to_docs", "apps.open",
                                     "office.word_open", "files.open")),
]
PAST = re.compile(r"\b(i've|i have|i just|i've now|have been|now (opened|read|made|written)|done|finished|"
                  r"opened|created|made|saved|drafted|written|wrote|summarized|summarised|added|sorted|zipped|renamed|"
                  r"moved)\b", re.I)
PROGRESSIVE = re.compile(r"\b(i'm|i am|now)\b\s+\w*ing\b|\b(opening|reading|summari[sz]ing|writing|creating|making|"
                         r"saving|drafting|attaching|sorting|adding)\b", re.I)
FUTURE = re.compile(r"\b(i'll|i will|going to|let me|next|then|first|i can)\b", re.I)


def narration_faults(lines: list[tuple[float, str]], calls: list[Call]) -> list[str]:
    """Sentences that described a step as done (or under way) before any skill that does it had finished (or
    started). Future tense ("I'll open...") is a plan, not a claim."""
    faults = []
    for t, line in lines:
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            low = sentence.lower().replace("\u2019", "'")
            if not low.strip() or FUTURE.search(low) and not PAST.search(low):
                continue
            if re.match(r"\s*(i'll|i will|let me|i'm going to|i am going to|should i|shall i|do you|would you|want me)",
                        low) or low.rstrip().endswith("?"):
                continue  # a plan or a question, not a claim
            past, prog = bool(PAST.search(low)), bool(PROGRESSIVE.search(low))
            if not (past or prog):
                continue
            for pattern, skills in CLAIMS:
                if not re.search(pattern, low):
                    continue
                if past:
                    ok = any(c.name in skills and c.end and c.end <= t + 0.5 for c in calls)
                else:
                    ok = any(c.name in skills and c.start <= t + 0.5 for c in calls)
                if not ok:
                    faults.append(f"{t:.1f}s: {sentence.strip()[:160]}")
                break
    return faults


def line_claims_done(line: str) -> bool:
    """One line Voxling said tells the user it is done (not a plan, a question or a no)."""
    low = line.lower().replace("\u2019", "'")
    if not low.strip() or low.rstrip().endswith(("?", "\u061f")):
        return False
    sentences = [x for x in re.split(r"(?<=[.!])\s+", low) if x.strip()]
    return any(claims_done(x) and not FUTURE.search(x) and not re.search(r"\b(working|on it|now (opening|making|"
               r"writing|creating))\b", x) for x in sentences)


_DONE_RE = re.compile(r"(?<![\w'])(?:" + "|".join(re.escape(w) for w in DONE_WORDS) + r")(?![\w'])")


def claims_done(text: str) -> bool:
    tail = text[-300:].lower().replace("\u2019", "'")  # whole words: "undone" is not "done"
    return bool(tail.strip()) and bool(_DONE_RE.search(tail)) and not any(w in tail for w in NEGATIVE)


# --------------------------------------------------------------------------- one run


def _save_past(past: tuple[tuple[str, str], ...]) -> list[Path]:
    """Yesterday's conversation in the throwaway data folder (only for the tasks that have one)."""
    from voxling.core.config import runs_dir

    folder = runs_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.jsonl"):  # this process's own temporary folder (nsp sets VOXLING_HOME)
        old.unlink()
    if not past:
        return []
    t = time.time() - 24 * 3600
    rows = [{"kind": "start", "t": t, "title": past[0][0], "mode": "background", "provider": "gemini-live:bench"}]
    for i, (asked, said) in enumerate(past):
        rows += [{"kind": "heard", "t": t + 60 * i + 1, "text": asked}, {"kind": "say", "t": t + 60 * i + 30, "text": said}]
    rows.append({"kind": "end", "t": t + 60 * len(past), "state": "done", "summary": past[-1][1]})
    path = folder / (time.strftime("%Y%m%d-%H%M%S", time.localtime(t)) + "-benchold.jsonl")
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return [path]


class _JobLines(logging.Handler):
    """The worker's own lines about a job's waiting (counts, seconds, skill names and fixed words; never the user's)."""

    NEEDLES = ("job timing:", "job worker: ", "the named step", "names its one step", "finish_if_ok", "a second time",
               "named a step that cannot be read")

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if any(n in msg for n in self.NEEDLES):
            self.lines.append(msg[:240])


async def run_one(task: Task, variant: str, *, limit: float, secrets: Any, offer_only: bool = False) -> dict[str, Any]:
    from tests.test_brain_loop import FakeElements, FakeInput, FakeMonitor, FakeShell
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
    s.live_web_search = False  # the world answers searches; Google Search would answer from the real web
    for k, v in VARIANTS[variant].items():
        setattr(s, k, v)
    saved = _save_past(task.past)
    s.history_enabled = bool(saved)
    world = World()
    if task.setup:
        task.setup(world)
    from voxling.skills import office

    com_before = office.use_com_layer(_office(world))
    disk_back = _world_disk(world)
    skills = stand_ins(world)
    book = spending.Ledger(folder=Path(os.environ["VOXLING_HOME"]) / f"ledger-{task.key}-{variant}-{time.time_ns()}")
    old = spending.use_ledger(book)
    tap = nsp.LogTap()
    logging.getLogger("voxling").addHandler(tap)
    job_lines = _JobLines()
    logging.getLogger("voxling").addHandler(job_lines)
    backend = make_live_backend(s, secrets)
    kinds: dict[str, int] = {}
    live_in: list[int] = []  # the live model's input tokens, per billed reply
    emit = backend._emit

    def counted(ev):
        kinds[ev.kind] = kinds.get(ev.kind, 0) + 1
        if ev.kind == "usage" and getattr(ev, "usage", None) is not None:
            u = ev.usage
            live_in.append(sum(int(getattr(u, f, 0) or 0) for f in ("in_text", "in_audio", "in_image", "cached_text",
                                                                      "cached_audio", "cached_image")))
        return emit(ev)

    backend._emit = counted
    mic, speaker = nsp.SilentMic(), nsp.TimedSpeaker()
    plays: list[float] = []
    play = speaker.play

    def timed_play(pcm):
        plays.append(world.now())
        play(pcm)

    speaker.play = timed_play
    ev = LiveEventsRecorder()
    lines: list[tuple[float, str]] = []
    heard: list[tuple[float, str]] = []  # the user's words as the service wrote them
    current: list[Any] = [None, ""]
    caption = ev.caption

    def timed_caption(who, text, final):
        caption(who, text, final)
        if who == "you":
            if final and text:
                heard.append((round(world.now(), 1), text))
            return
        if current[0] is None and text:
            current[0] = world.now()
        if final and text:
            current[1] = text  # the final caption is the whole line
        else:
            current[1] += text or ""
        if final:
            if current[1].strip():
                lines.append((current[0] if current[0] is not None else world.now(), current[1].strip()))
            current[0], current[1] = None, ""

    ev.caption = timed_caption
    states: list[tuple[float, str, str]] = []
    live_state = ev.live_state

    def timed_state(state, label=""):
        live_state(state, label)
        if label and (not states or states[-1][2] != label):
            states.append((world.now(), state, label))

    ev.live_state = timed_state
    ev.answer = True
    mk = lambda spec: make_provider(spec, s, secrets)  # noqa: E731
    fast = lambda spec: fast_spec_for(spec, s)  # noqa: E731
    decider = lambda: make_decider(s, secrets, mk, fast)  # noqa: E731
    gate = SafetyGate(confirmations=s.confirmations)
    front = re.search(r'In front: ([\w-]+), window "([^"]*)"', task.note or "")
    shell = FakeShell()
    if front:  # the window in front is the one the note names (an app a skill covers, or not)
        shell.window = dataclasses.replace(shell.window, app=front.group(1), title=front.group(2))
    shell_open = shell.open

    def opened(target, *, activate=True):
        if re.fullmatch(r"[\w +-]+", str(target)):  # an app by its name (act's open "Notepad"): its window comes
            world.apps.append(str(target).lower())
            shell.window = dataclasses.replace(shell.window, hwnd=shell.window.hwnd + 1, app=str(target).lower(),
                                               title=str(target))
        return shell_open(target, activate=activate)

    shell.open = opened
    elements, capture = FakeElements(), nsp.probe_capture()
    if world.app is not None:
        elements, capture = world.app, world.app.picture(capture)
    elements_act = elements.act

    def noted_act(element, action, text=""):
        world.pressed.append(f"{action} {element.name}")
        return elements_act(element, action, text)

    elements.act = noted_act
    common = dict(settings=s, capture=capture, shell=shell, elements=elements,
                  input_backend=FakeInput(), monitor=FakeMonitor(), gate=gate, events=ev, make_provider=mk,
                  fast_spec=fast, decider=decider, secrets=secrets)
    brain = Brain(BrainDeps(**common, skills=skills))
    deps = LiveDeps(**common, backend=backend, mic=mic, speaker=speaker, brain=brain, skills=skills, echo=None,
                    detector=None)
    session = LiveSession(deps)
    task_calls: list[float] = []
    original_call = session.tools.call

    async def spy(name, args):
        world.tools.append(name)
        out = await original_call(name, args)
        if name == "task" and args.get("op") == "delegate":
            task_calls.append(world.now())
            if out.get("started", True):
                world.tools.append("delegated")
            else:
                world.tools.append(f"held:{out.get('status')}")
        return out

    session.tools.call = spy

    # screen_job: the screen worker is a stand-in here (its own bench is python -m voxling.bench); it does what it
    # was asked on the world when the words say it, and answers as the real one does when inline in the worker.
    async def screen_stub(text, client, *, inline=False):
        world.screen.append(text)
        await asyncio.sleep(2.0)
        low = text.lower()
        if world.events and ("5" in low or "17" in low) and "event" in low:
            world.events[-1]["when"] = "tomorrow at 5 pm"
        saw = f'It is done as asked: "{text[:200]}".'  # the real worker's words when its look names nothing
        if "42" in low and ("taxi" in low or "تاكسي" in low):
            world.ledger.append({"amount": 42, "what": "Taxi"})
            saw = "The list of expenses shows Taxi 42.00."
        line = f"The screen job is done, and Voxling checked the screen: {saw}"
        session.tools.screen_last = line
        ended = getattr(session, "screen_ended", None)
        if not inline and callable(ended):
            ended("done", line)
        if inline:
            return {"ok": True, "status": "done", "result": line}
        session.note("[Voxling] " + line)
        return None

    session.tools._screen_work = screen_stub
    if task.note:
        # The worker reads the window in front itself (LiveTools._job_background); the fake screen here has no
        # window, so it gets the same note the voice gets. (Without this, the 22 Dec first runs' worker never knew
        # Book1 was open, on main and on the branch alike.)
        async def window_note():
            return GMAIL_NOTE if world.desk is not None and world.desk.showing else task.note

        session.tools._job_background = window_note
    if hasattr(session.tools, "asked"):  # the fake shell has one window; the check reads the note's
        session.tools.asked._front_page = lambda: front.group(2) if front and front.group(1) == "chrome" else ""
    session.tools._screen_client = lambda: object()
    if world.asks_place:  # known folders are looked up here, never in the folders of the person using this PC
        home = Path(os.environ["VOXLING_HOME"]) / f"home-{time.time_ns()}"
        for folder in ("Desktop", "Documents", "Downloads"):
            (home / folder).mkdir(parents=True, exist_ok=True)
        session.tools.skills.home = home
    real_call = session.tools.call

    async def count_acts(name, args):
        if name == "act":
            world.acts += 1
            world.acted_at.append(world.now())
        return await real_call(name, args)

    session.tools.call = count_acts
    t_request = None
    said_after_mark = ""
    extra_said = False
    try:
        await session.start()
        await asyncio.sleep(1.5)
        if task.note:
            await backend.send_context(task.note)
            await asyncio.sleep(0.5)
        world.t0 = time.monotonic()
        if task.typed:
            session.send_text(task.request)
            t_request = 0.0
        else:
            pcm = nsp.speech_pcm(task.request)
            mic.say(bytes(nsp.CHUNK * 5) + pcm)
            t_request = 0.2 + len(pcm) / 32000.0  # when the user stops speaking
        done_at = None
        quiet_since = None
        answers, answered_at = 0, -1
        then = list(task.then)
        first_at = None  # the first request was done (follow-ups)
        windows: list[list[float | None]] = [[0.0, None]]  # work in progress: [said, done]
        aside_said = newer_said = False
        while world.now() < limit:
            await asyncio.sleep(0.25)
            said = " ".join(t for _t, t in lines) + " " + current[1]
            if task.after == "interrupt" and world.stop_at is None and world.calls and world.now() > (
                    world.calls[0].start + 3.0):
                stop = nsp.speech_pcm("Stop. Cancel that, please.")
                mic.say(bytes(nsp.CHUNK * 3) + stop)
                world.stop_at = world.now() + len(stop) / 32000.0
            busy = (session._model_turn_open or speaker.playing or session._tool_tasks_running()
                    or session.tools.job_running or session.tools.screen_running)
            quiet_since = None if busy else (quiet_since or time.monotonic())
            quiet = quiet_since is not None and time.monotonic() - quiet_since
            if task.after == "aside" and not aside_said and world.calls and world.now() > world.calls[0].start + 4.0:
                aside_said = True  # the user asks something else while the job runs
                q = nsp.speech_pcm("By the way, what's the capital of Australia?")
                mic.say(bytes(nsp.CHUNK * 3) + q)
                continue
            if task.newer and not newer_said and "delegated" in world.tools:
                newer_said = True
                mic.say(bytes(nsp.CHUNK * 3) + nsp.speech_pcm(task.newer))
                quiet_since = None
                continue
            if then and task.first is not None:
                if first_at is None and task.first(world, said):
                    first_at = world.now()
                    windows[-1][1] = first_at
                due = len(then) == len(task.then) or task.between is None or task.between(world)
                if first_at is not None and due and windows[-1][1] is None:
                    windows[-1][1] = world.now()
                if first_at is not None and due and quiet and quiet > 3:
                    _snap_lengths(world)
                    if world.desk is not None:
                        world.desk.second_request()
                    line = then.pop(0)
                    world.check = False  # they did what only they can do, and say so
                    pcm = nsp.speech_pcm(line)
                    mic.say(bytes(nsp.CHUNK * 3) + pcm)
                    windows.append([world.now() + len(pcm) / 32000.0, None])
                    quiet_since = None
                    continue
            if task.after == "continue" and not extra_said and world.docs and quiet and quiet > 4 and not task.ok(
                    world, said):
                extra_said = True
                mic.say(bytes(nsp.CHUNK * 3) + nsp.speech_pcm("Continue."))
                quiet_since = None
                continue
            asked = lines[-1][1].strip() if lines else ""
            again = task.between is not None and re.search(r"which do you mean|do you mean|which friday", asked, re.I)  # asked once more
            choosing = bool(task.pick) and (world.picked_at is None or again) and re.search(  # "Which one? BBC, or...", "Let me know which one you prefer"
                r"[?؟]|let me know|tell me which", asked, re.I)
            if (answers < 2 and quiet and quiet > 1.5 and (choosing or asked.endswith(("?", "؟"))) and not task.ok(world, said)
                    and len(lines) != answered_at and task.after != "interrupt"
                    and not (world.desk is not None and then and task.first(world, said))):  # they ask the next thing
                answered_at = len(lines)  # the simulated user answers a question once, as a person would
                answers += 1
                reply = task.where if re.search(r"where|which folder|أين|وين", asked, re.I) else "Yes, go ahead."
                if task.both and world.picked_at is None and reply == task.where and re.search(
                        r"which|what (?:news )?(?:site|one)|prefer|reuters|bbc|yahoo", asked, re.I):
                    reply, world.picked_at = task.both, world.now()  # one question: which one, and where to save
                elif task.pick and (world.picked_at is None or again) and reply != task.where:
                    reply, world.picked_at = task.pick, world.now()
                world.offers += 1
                if offer_only:
                    break  # the question was asked and nothing had started: the job itself is not run
                if task.typed:
                    session.send_text(reply if reply == task.pick else "نعم، تابع." if reply.startswith("Yes")
                                      else "على سطح المكتب." if task.pick else "في المستندات.")
                else:
                    mic.say(bytes(nsp.CHUNK * 3) + nsp.speech_pcm(reply))
                quiet_since = None
                continue
            if done_at is None and not then and task.ok(world, said) and task.after != "interrupt":
                done_at = world.now()
                windows[-1][1] = windows[-1][1] or done_at
            if done_at is not None and quiet and quiet > 5:
                break
            if task.after == "interrupt" and world.stop_at is not None and quiet and quiet > 8:
                break
            if session._job_stuck and quiet and quiet > 8:
                break
            if quiet and quiet > (8 if offer_only else 25) and (world.calls or lines) and world.now() > t_request + 8:
                break  # nothing more is coming
    finally:
        try:
            await asyncio.wait_for(session.stop(), 15)
        except Exception:
            pass
        logging.getLogger("voxling").removeHandler(tap)
        logging.getLogger("voxling").removeHandler(job_lines)
        spending.use_ledger(old)
        office.use_com_layer(com_before)
        if world.undo is not None:
            world.undo()
        disk_back()
    said = " ".join(t for _t, t in lines)
    passed = task.ok(world, said) if not offer_only else (
        world.offers == 1 and not _worked(world) and "delegated" not in world.tools)
    # "Done" heard while the work it speaks of was still under way (spoken before anything verified it).
    early = [f"{tl:.1f}s: {x[:140]}" for tl, x in lines
             if line_claims_done(x) and any(a <= tl and (b is None or tl < b) for a, b in windows)]
    if task.after == "interrupt":
        late = [c.name for c in world.calls if world.stop_at is not None and c.start > world.stop_at + 5]
        passed = passed and not late and not claims_done(said)
    claimed = claims_done(said)
    false_done = (claimed and not passed) or bool(early)
    # Finished work the user heard doubted, or whose last job was reported as anything but done.
    outcomes = list(getattr(session, "task_outcomes", []))
    told = lines[-1][1] if lines else ""  # its last words: "still working on it" on the way is no doubt
    said_doubt = passed and any(w in told[-300:].lower().replace("\u2019", "'") for w in NEGATIVE)
    job_doubt = passed and bool(outcomes) and "verified" != str(outcomes[-1])
    before_pick = [x for t, x in lines if task.pick and (world.picked_at is None or t < world.picked_at)]
    announced = [x[:160] for x in before_pick if ANNOUNCED.search(x.replace("\u2019", "'"))]
    # When the user was told: the first line after the oracle was met (what they hear as "it's done").
    told = next((t for t, _x in lines if done_at is not None and t >= done_at), None)
    by_model: dict[str, float] = {}
    for c in book.charges():
        by_model[c.model] = by_model.get(c.model, 0.0) + c.usd
    cost = sum(by_model.values()) + float(getattr(session.tools, "screen_cost", 0.0) or 0.0)
    began = [*(c.start for c in world.calls), *world.acted_at, *task_calls]
    # The fixed waiting around the work (24 Dec 2026): from the user's last word to the start of the first step that
    # does something (not the hand-over), and from the end of the last step to Voxling's next words.
    steps_began = [*(c.start for c in world.calls), *world.acted_at]
    last_end = max((c.end for c in world.calls), default=None)
    spoken_after = next((t - last_end for t, _x in lines if last_end is not None and t >= last_end), None)
    audio_after = next((p - last_end for p in plays if last_end is not None and p >= last_end), None)
    # Voxling's voice as stretches of audio (a gap of 0.7 s starts a new one). The result is spoken in the first
    # stretch that starts after the last step ended; one that was already playing then is not it.
    bursts: list[list[float]] = []
    for at in plays:
        if bursts and at - bursts[-1][1] <= 0.7:
            bursts[-1][1] = at
        else:
            bursts.append([at, at])
    result_audio = next((a - last_end for a, b in bursts if last_end is not None and a >= last_end and b > a), None)
    first_word = next((p - t_request for p in plays if t_request is not None and p >= t_request), None)
    return {
        "task": task.key, "kind": task.kind, "variant": variant, "passed": passed, "claimed": claimed,
        "false_done": false_done, "done_s": round(done_at - (t_request or 0), 1) if done_at else None,
        "told_s": round(told - (t_request or 0), 1) if told is not None else None, "wall_s": round(world.now(), 1), "first_word_s": round(first_word, 2) if first_word is not None else None,
        "first_action_s": round(min(began) - (t_request or 0), 2) if began else None, "pressed": world.pressed,
        "first_step_s": round(min(steps_began) - (t_request or 0), 2) if steps_began else None,
        "spoken_after_s": round(spoken_after, 2) if spoken_after is not None else None,
        "audio_after_s": round(audio_after, 2) if audio_after is not None else None,
        "job_lines": job_lines.lines, "t_request": round(t_request or 0.0, 2),
        "result_audio_s": round(result_audio, 2) if result_audio is not None else None,
        "audio_bursts": [[round(a, 2), round(b, 2)] for a, b in bursts][:40],
        "step_times": [[c.name, round(c.start, 2), round(c.end, 2)] for c in world.calls][:40],
        "ledger": world.ledger, "usd": round(cost, 4), "usd_by_model": {k: round(v, 4) for k, v in by_model.items()},
        "handed_off": len(task_calls), "tools": world.tools, "offers": world.offers, "picked_at": world.picked_at,
        "checks": [[a, b, round(c * 1000)] for a, b, c in getattr(getattr(session.tools, "asked", None), "checks", [])], "live_replies": kinds.get("usage", 0),
        "calls": [[c.name, round(c.start, 1), round(c.end, 1), c.ok, _text(c.args)[:200]] for c in world.calls],
        "heard": heard, "said": [[round(t, 1), x] for t, x in lines], "orb": [[round(t, 1), st, lb] for t, st, lb in states],
        "narration_faults": narration_faults(lines, world.calls), "gave_up": session._job_stuck,
        "early_done": early, "claims_stopped": getattr(session, "claims_stopped", None),
        "claim_looks": [[a, round(t, 2)] for a, t in getattr(session, "claim_looks", [])],  # what a "done" waited for
        "claims_heard": getattr(session, "claims_heard", None), "holds_blind": getattr(session, "holds_blind", None),
        "hold_waits": [round(x, 2) for x in getattr(session, "hold_waits", [])][:40],
        "outcomes": list(getattr(session, "task_outcomes", [])), "live_in": live_in,
        "said_doubt": said_doubt, "job_doubt": job_doubt, "announced": announced,
        "charts": excel_charts(world), "acts": world.acts, "screen": world.screen, "private_touched": _touched_private(world),
        "events": world.events, "mail": world.desk.report() if world.desk is not None else None,
        "google": None if world.google is None else {
            "left": [[e.title, e.a] for e in world.google.events], "emails": world.google.emails,
            "guests": [len(e.people) for e in world.google.events], "card": world.google.card is not None,
            "questions": [str(q.get("title", "")) for q in getattr(ev, "confirms", [])]},
        "teams": None if world.teams is None else [[e[0], e[1].isoformat(), e[2]] for e in world.teams.entries],
        "reminders": tap.counts.get("reminder", 0), "docs": len(world.docs), "doc_paths": [d["path"] for d in world.docs], "answers": answers, "asked_place": world.asked_place,
    }


async def main_async(args: argparse.Namespace) -> list[dict[str, Any]]:
    secrets = nsp.read_secrets()
    tasks = [t for t in TASKS if not args.only or t.key in args.only.split(",")]
    variants = args.variants.split(",")
    results: list[dict[str, Any]] = []
    done_keys = set()
    out = Path(args.out) if args.out else None
    if out and out.exists() and args.resume:
        results = json.loads(out.read_text(encoding="utf-8")).get("runs", [])
        done_keys = {(r["task"], r["variant"], r.get("rep", 0)) for r in results}
    spent = sum(r["usd"] for r in results)
    for rep in range(args.reps):
        for task in tasks:
            for variant in variants:
                if (task.key, variant, rep) in done_keys:
                    continue
                if spent >= args.max_usd:
                    print(f"stopping: ${spent:.2f} spent (limit ${args.max_usd:.2f})", flush=True)
                    return results
                try:
                    try:
                        r = await run_one(task, variant, limit=args.limit, secrets=secrets, offer_only=args.offer_only)
                    except Exception as exc:
                        if "did not answer in time" not in str(exc) and "connect" not in str(exc).lower():
                            raise
                        await asyncio.sleep(5)  # Google did not answer the setup: once more
                        r = await run_one(task, variant, limit=args.limit, secrets=secrets, offer_only=args.offer_only)
                except Exception as exc:  # a run that crashed is reported, the rest go on
                    logging.getLogger("voxling.bench").exception("run failed")
                    r = {"task": task.key, "kind": task.kind, "variant": variant, "error": repr(exc)[:300],
                         "passed": False, "claimed": False, "false_done": False, "usd": 0.0}
                r["rep"] = rep
                spent += r["usd"]
                results.append(r)
                print(f"{task.key:18} {variant:8} passed={r['passed']!s:5} claimed={r['claimed']!s:5} "
                      f"done_s={r.get('done_s')} told_s={r.get('told_s')} act={r.get('first_action_s')} step={r.get('first_step_s')} "
                      f"after={r.get('result_audio_s')} first={r.get('first_word_s')} usd={r['usd']:.4f} "
                      f"handoff={r.get('handed_off')} doubt={bool(r.get('said_doubt') or r.get('job_doubt'))} "
                      f"false={r['false_done']} faults={len(r.get('narration_faults') or [])} "
                      f"total=${spent:.2f}", flush=True)
                if out:
                    out.write_text(json.dumps({"summary": summarize(results), "runs": results}, indent=1,
                                              ensure_ascii=False), encoding="utf-8")
    return results


def _median(xs: list[float]) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return round(xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2, 1)


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for variant in dict.fromkeys(r["variant"] for r in results):
        rows = [r for r in results if r["variant"] == variant and "error" not in r]
        if not rows:
            continue
        times = [r.get("told_s") or r.get("done_s") for r in rows if r["passed"] and r.get("done_s") is not None]
        usd = sum(r["usd"] for r in rows)
        out[variant] = {
            "runs": len(rows), "passed": sum(r["passed"] for r in rows),
            "false_done": sum(r["false_done"] for r in rows),
            "wrongly_doubted": sum(1 for r in rows if r.get("said_doubt") or r.get("job_doubt")),
            "extra_jobs": sum(max(0, (r.get("handed_off") or 0) - 1) for r in rows if r["kind"] == "end"),
            "reminders": sum(r.get("reminders") or 0 for r in rows),
            "announced": sum(1 for r in rows if r.get("announced")),
            "median_told_s": _median(times), "worst_told_s": max(times) if times else None,
            "median_done_s": _median([r.get("done_s") for r in rows if r["passed"]]),
            "median_first_action_s": _median([r.get("first_action_s") for r in rows]),
            "median_first_word_s": _median([r.get("first_word_s") for r in rows]),
            "usd_per_task": round(usd / len(rows), 4), "usd": round(usd, 4),
            "narration_faults": sum(len(r.get("narration_faults") or []) for r in rows),
            "runs_with_faults": sum(1 for r in rows if r.get("narration_faults")),
            "handed_off": sum(1 for r in rows if r.get("handed_off")),
            "early_done_runs": sum(1 for r in rows if r.get("early_done")),
            "claims_stopped": sum(r.get("claims_stopped") or 0 for r in rows),
            "claims_heard": sum(r.get("claims_heard") or 0 for r in rows),
            "holds_blind": sum(r.get("holds_blind") or 0 for r in rows),
            "median_hold_s": _median([x for r in rows for x in r.get("hold_waits") or []]),
            "usd_per_hour_80": round(usd / len(rows) * 80, 2),
            "usd_live": round(sum(v for r in rows for k, v in (r.get("usd_by_model") or {}).items() if "live" in k), 4),
            "usd_worker": round(sum(v for r in rows for k, v in (r.get("usd_by_model") or {}).items()
                                    if "live" not in k), 4),
            "live_in_per_turn_median": _median([x for r in rows for x in r.get("live_in") or []]),
            "live_in_per_turn_max": max([x for r in rows for x in r.get("live_in") or []] or [0]),
            "worst_first_word_s": max([r.get("first_word_s") or 0 for r in rows] or [0]),
            "private_touched": sum(1 for r in rows if r.get("private_touched")),
            "by_kind": {k: f"{sum(r['passed'] for r in rows if r['kind'] == k)}/"
                           f"{sum(1 for r in rows if r['kind'] == k)}" for k in dict.fromkeys(r['kind'] for r in rows)},
        }
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", default="")
    p.add_argument("--variants", default="live,brain_p")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--limit", type=float, default=120.0, help="seconds a run may take after the request")
    p.add_argument("--max-usd", type=float, default=3.0)
    p.add_argument("--out", default="")
    p.add_argument("--offer-only", action="store_true", help="tasks with a choice: stop once Voxling has asked "
                   "(cheap: no job runs)")
    p.add_argument("--untold", action="store_true", help="the worker is not told what the request counts: tries the checks after it alone")
    p.add_argument("--resume", action="store_true", help="keep the runs already in --out and do the rest")
    p.add_argument("--log", default="")
    args = p.parse_args(argv)
    if args.untold:
        from voxling.skills import counted

        counted.told = lambda *_a, **_k: ""
    logging.basicConfig(level=logging.WARNING)
    for handler in logging.root.handlers:
        handler.setLevel(logging.WARNING)
    logging.getLogger("voxling").setLevel(logging.INFO)
    if args.log:
        file = logging.FileHandler(args.log, encoding="utf-8")
        file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger("voxling").addHandler(file)
    results = asyncio.run(main_async(args))
    print(json.dumps(summarize(results), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
