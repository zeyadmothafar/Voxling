"""Bench: how long "six articles, each summarised into its own Word document, then an email" takes, part by part.

    python scripts/docs_speed_bench.py summaries --models gemini:gemini-4-hydrogen,gemini:gemini-4-neon --reps 2
    python scripts/docs_speed_bench.py summaries --models gemini:gemini-4-hydrogen --effort low --tokens 900 --at-once 4
    python scripts/docs_speed_bench.py kinds --models gemini:gemini-4-neon --reps 2   # Arabic news, sheets, files:
                                                                 # the fast model beside the text model
    python scripts/docs_speed_bench.py word                      # six documents through office.word_many
    python scripts/docs_speed_bench.py word --through-word       # the same through a hidden Word of its own (before)
    python scripts/docs_speed_bench.py job --out job.json        # the whole job, then the email step, real code
    python scripts/docs_speed_bench.py job --no-place            # no place named: asked, answered after 6 s
    VOXLING_BENCH_SRC=<src of the code before> python scripts/docs_speed_bench.py job --through-word   # the before

What is real: the app's own code for the whole job (``web.articles_to_docs`` through the skill runner, with its
checks, counts and read-backs), the summaries (the user's Gemini key, read as the app reads it and never printed;
each call is booked in a throwaway ledger and its cost is reported), the Word files and the email step's reading
and writing (``web.mail_with_files``).

What is a stand-in: the news site (six made-up articles of ordinary length, ``docs_speed_articles.py``), the
browser (listing, opening and reading the stories take as long as the app's log of 24 Dec 2026 says they took:
0.6 s, 2.4 s and 0.9 s) and the email draft itself (``web.mail_draft`` only records what it was handed). Nothing
on this PC is opened or touched: every file goes to a temporary folder, and ``--through-word`` starts a hidden
Word of its own, never the user's (it is not run while Word is open).

A summary's quality is checked by a rule that needs no judge: every number in a summary must be a number of its
article (``invented_numbers``), and the summary is printed beside its article's headline for reading.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("VOXLING_BENCH_SRC") or str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
TMP = Path(tempfile.mkdtemp(prefix="voxling-docs-speed-"))
os.environ["VOXLING_HOME"] = str(TMP / "voxling")  # never the user's own data
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from docs_speed_articles import ARTICLES, URLS  # noqa: E402

from voxling.core import spending  # noqa: E402
from voxling.core.config import Settings  # noqa: E402
from voxling.skills.base import FunctionSkill, Risk, SkillContext, SkillResult, load_all  # noqa: E402

log = logging.getLogger("voxling.bench.docs")
LINKS_S, OPEN_S, READ_S = 0.6, 2.4, 0.9  # the browser steps, as long as they took on 24 Dec 2026
REQUEST = ("Open Example News, take the top six news articles and summarise each into its own Word document on my "
           "desktop.")
MAIL = "Now put a short summary of those articles in a new Gmail email and attach the six documents."


def secrets() -> Any:
    from voxling.win.credentials import CredentialStore

    return CredentialStore()


def ledger(tag: str) -> spending.Ledger:
    book = spending.Ledger(folder=TMP / "voxling" / f"ledger-{tag}-{time.time_ns()}")
    spending.use_ledger(book)
    return book


def usd(book: spending.Ledger) -> float:
    return round(sum(c.usd for c in book.charges()), 5)


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def invented_numbers(summary: str, article: str) -> list[str]:
    """Numbers a summary states that its article does not (a made-up fact shows first as a made-up number)."""
    have = {n.replace(",", "") for n in _NUMBER.findall(article)}
    return [n for n in _NUMBER.findall(summary) if n.replace(",", "") not in have and n.rstrip(".") not in have]


# --------------------------------------------------------------------------- summaries


async def summaries(args: argparse.Namespace) -> list[dict[str, Any]]:
    from voxling.skills import summarize

    out: list[dict[str, Any]] = []
    for spec in args.models.split(","):
        for rep in range(args.reps):
            s = Settings()
            s.provider = spec
            ctx = SkillContext(settings=s, secrets=secrets())
            for name, value in (("EFFORT", args.effort), ("MAX_TOKENS", args.tokens), ("CONCURRENCY", args.at_once)):
                if value is not None and hasattr(summarize, name):
                    setattr(summarize, name, value)
            book = ledger("summaries")
            items = [(title, text) for title, text in ARTICLES[:args.count]]
            started = time.perf_counter()
            made = await summarize.summarize(items, ctx, language=args.language, kind="article")
            took = time.perf_counter() - started
            texts = [f"{m.title}\n{m.text()}" if m else "" for m in made]
            row = {"model": getattr(summarize, "model_used", lambda _c: spec)(ctx), "asked": spec, "rep": rep,
                   "seconds": round(took, 2), "written": sum(1 for m in made if m), "of": len(made),
                   "usd": usd(book), "words": [len(t.split()) for t in texts],
                   "invented": [invented_numbers(t, a[1]) for t, a in zip(texts, ARTICLES)],
                   "effort": getattr(summarize, "EFFORT", None), "tokens": getattr(summarize, "MAX_TOKENS", None),
                   "at_once": getattr(summarize, "CONCURRENCY", None), "summaries": texts}
            out.append(row)
            print(f"{row['model']:34} rep {rep}: {row['written']} of {row['of']} in {row['seconds']:5.2f} s, "
                  f"${row['usd']:.4f}, words {row['words']}, invented numbers {sum(len(x) for x in row['invented'])}",
                  flush=True)
    return out


# --------------------------------------------------------------------------- other kinds of text


_INDIC = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ARABIC_LETTER = re.compile(r"[\u0600-\u06ff]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")


class _Cuts(logging.Handler):
    """Counts the summaries the summary writer says were cut at the length limit."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.n = 0

    def emit(self, record: logging.LogRecord) -> None:
        found = re.search(r"(\d+) cut at the length limit", record.getMessage())
        if found:
            self.n += int(found.group(1))


async def kinds(args: argparse.Namespace) -> list[dict[str, Any]]:
    """Arabic news, a spreadsheet's data and attached files, each by the fast model and by the text model: how
    long, what it costs, numbers that are not in the text (a sum or a share the model worked out itself shows
    here), whether an Arabic summary is in Arabic, and whether a reply was cut at the length limit."""
    from docs_speed_articles import ARABIC_ARTICLES, FILES, SHEETS

    from voxling.skills import summarize, xlsx_text

    sets = {
        "arabic": ("ar", [(t, x, "article") for t, x in ARABIC_ARTICLES]),
        "sheet": ("en", [(name, xlsx_text.values_text(values, sheet=name), "sheet") for name, values in SHEETS]),
        "file": ("en", [(name, text, "file") for name, text in FILES]),
    }
    cuts = _Cuts()
    logging.getLogger("voxling.skills.summarize").addHandler(cuts)
    out: list[dict[str, Any]] = []
    spec = args.models.split(",")[0]
    for which in ("fast", "own"):
        summarize.FAST_KINDS = frozenset({"article", "file", "sheet"}) if which == "fast" else frozenset()
        for rep in range(args.reps if which == "fast" else 1):
            for name, (language, items) in sets.items():
                if args.only and name not in args.only.split(","):
                    continue
                s = Settings()
                s.provider = spec
                ctx = SkillContext(settings=s, secrets=secrets())
                book = ledger(f"kinds-{which}-{name}")
                cuts.n = 0
                started = time.perf_counter()
                made = await summarize.summarize(items, ctx, language=language)
                took = time.perf_counter() - started
                texts = [f"{m.title}\n{m.text()}" if m else "" for m in made]
                row = {"kind": name, "by": which, "model": summarize.model_used(ctx) if which == "fast" else spec,
                       "rep": rep, "seconds": round(took, 2), "written": sum(1 for m in made if m), "of": len(made),
                       "usd": usd(book), "words": [len(t.split()) for t in texts], "cut": cuts.n,
                       "invented": [invented_numbers(t.translate(_INDIC), item[1].translate(_INDIC))
                                    for t, item in zip(texts, items)],
                       "arabic_share": [round(len(_ARABIC_LETTER.findall(t)) /
                                              max(1, len(_ARABIC_LETTER.findall(t)) + len(_LATIN_LETTER.findall(t))), 2)
                                        for t in texts],
                       "summaries": texts}
                out.append(row)
                print(f"{name:7} by the {which:4} model ({row['model']}) rep {rep}: {row['written']} of {row['of']} in "
                      f"{row['seconds']:5.2f} s, ${row['usd']:.4f}, words {row['words']}, numbers not in the text "
                      f"{row['invented']}, cut {row['cut']}, Arabic letters {row['arabic_share']}", flush=True)
    return out


# --------------------------------------------------------------------------- Word files


def _docs(n: int) -> list[dict[str, Any]]:
    docs = []
    for i, (title, text) in enumerate(ARTICLES[:n]):
        lines = [l for l in text.split("\n") if l.strip()][1:4]
        docs.append({"title": title, "paragraphs": [*({"style": "Normal", "text": l} for l in lines),
                                                    {"style": "List Bullet", "text": "A point of the summary."},
                                                    {"style": "Normal", "text": URLS[i]}]})
    return docs


def _runner(request: str) -> Any:
    from voxling.skills.runner import DraftTracker, SkillRunner

    home = TMP / f"home-{time.time_ns()}"
    for folder in ("Desktop", "Documents", "Downloads"):
        (home / folder).mkdir(parents=True)
    s = Settings()
    s.mode = "background"
    runner = SkillRunner(s, secrets=secrets())
    runner.home = home
    runner.drafts = DraftTracker(request)
    return runner


async def word(args: argparse.Namespace) -> list[dict[str, Any]]:
    from voxling.skills import office

    load_all()
    if args.through_word:
        if office.process_running("WINWORD.EXE"):
            print("Word is open: the hidden Word of this bench is not started beside it.")
            return []
        from voxling.skills import chains

        if "file_only" in (office.REGISTRY["office.word_new"].params.get("properties") or {}):
            # the code before: each document made in Word. The argument is taken out of the chain's call.
            real = chains._Steps.do

            async def through_word(self, name, call):
                return await real(self, name, {k: v for k, v in call.items() if k != "file_only"})

            chains._Steps.do = through_word
        layer = office.RealCom(private=True)
    else:
        from tests.test_skills_office import FakeCom

        layer = FakeCom()  # nothing may reach the Word of the person using this PC
    before = office.use_com_layer(layer)
    rows = []
    try:
        for rep in range(args.reps):
            runner = _runner(REQUEST)
            started = time.perf_counter()
            out = await runner.call("office.word_many", {"documents": _docs(args.count)}, mode="background")
            took = time.perf_counter() - started
            files = [p for p in (runner.home / "Desktop").glob("*.docx") if not p.name.startswith("~")]
            started_word = bool(getattr(layer, "running", None) or getattr(layer, "pids", None))
            rows.append({"through_word": bool(args.through_word), "rep": rep, "seconds": round(took, 2),
                         "status": out.get("status"), "verified": out.get("verified"), "files": len(files),
                         "word_started": started_word})
            print(f"{'through Word' if args.through_word else 'as files':12} rep {rep}: {len(files)} files in "
                  f"{took:5.2f} s, {out.get('status')}, verified {out.get('verified')}, Word started: {started_word}",
                  flush=True)
    finally:
        layer.shutdown()
        office.use_com_layer(before)
    return rows


# --------------------------------------------------------------------------- the whole job, then the email step


class Browser:
    """The news site and the browser: six stories listed, opened and read, each step as slow as on 24 Dec 2026."""

    def __init__(self, count: int) -> None:
        self.count = count
        self.calls: list[tuple[str, float, float]] = []
        self.t0 = time.perf_counter()
        self.drafts: list[dict[str, Any]] = []

    async def _took(self, name: str, seconds: float) -> None:
        started = time.perf_counter() - self.t0
        await asyncio.sleep(seconds)
        self.calls.append((name, round(started, 2), round(time.perf_counter() - self.t0, 2)))

    async def links(self, args: dict, ctx: Any) -> SkillResult:
        await self._took("web.links", LINKS_S)
        links = [{"n": i + 1, "text": ARTICLES[i][0], "url": URLS[i]} for i in range(self.count)]
        return SkillResult(True, f"{len(links)} article links.", {"links": links, "page_url": "https://news.example.com/",
                                                                  "page_title": "Example News"}, verified=True)

    async def open(self, args: dict, ctx: Any) -> SkillResult:
        await self._took("web.open", OPEN_S)
        urls = [str(u) for u in args.get("urls") or []]
        return SkillResult(True, f"Opened {len(urls)} pages in new tabs.", {"urls": urls, "opened": urls}, verified=True)

    async def read(self, args: dict, ctx: Any) -> SkillResult:
        await self._took("web.read", READ_S)
        pages = []
        for n, url in enumerate([str(u) for u in args.get("urls") or []]):
            i = URLS.index(url)
            pages.append({"n": n + 1, "url": url, "title": ARTICLES[i][0], "headline": ARTICLES[i][0],
                          "host": "news.example.com", "text": ARTICLES[i][1], "chars": len(ARTICLES[i][1])})
        return SkillResult(True, f"Read {len(pages)} of {len(pages)} pages.", {"pages": pages, "read": len(pages),
                                                                              "not_read": 0})

    async def draft(self, args: dict, ctx: Any) -> SkillResult:
        started = time.perf_counter() - self.t0
        self.drafts.append({"at": round(started, 2), "body": str(args.get("body") or ""),
                            "attachments": list(args.get("attachments") or [])})
        return SkillResult(True, "Opened a Gmail draft with the files attached. Not sent.",
                           {"draft_state": "open", "attachments": list(args.get("attachments") or [])}, verified=True)


def _stand_in(real: dict[str, Any], name: str, do: Any) -> None:
    skill = real[name]
    real[name] = FunctionSkill(name, skill.summary, dict(skill.params or {}), do,
                               describe_fn=lambda a, _n=name: _n, risk_fn=lambda a, ctx: Risk("safe"),
                               read_only=name != "web.mail_draft")


async def job(args: argparse.Namespace) -> list[dict[str, Any]]:
    from tests.test_skills_office import FakeCom
    from voxling.skills import office, web_read
    from voxling.skills.runner import DraftTracker

    rows = []
    if args.through_word and office.process_running("WINWORD.EXE"):
        print("Word is open: the hidden Word of this bench is not started beside it.")
        return []
    for spec in args.models.split(","):
        for rep in range(args.reps):
            # --through-word: a hidden Word of its own, for code that makes and reads documents through Word (the
            # code before this change: point VOXLING_BENCH_SRC at it). Otherwise nothing may reach Word at all.
            layer = office.RealCom(private=True) if args.through_word else FakeCom()
            before = office.use_com_layer(layer)
            windows = web_read.WINDOWS
            web_read.WINDOWS = lambda: []  # no browser window of the person using this PC is looked at
            tap = Tap()
            try:
                runner = _runner(REQUEST if not args.no_place else REQUEST.replace(" on my desktop", ""))
                runner.settings.provider = spec
                browser = Browser(args.count)
                registry = dict(runner.registry)
                _stand_in(registry, "web.links", browser.links)
                _stand_in(registry, "web.open", browser.open)
                _stand_in(registry, "web.read", browser.read)
                _stand_in(registry, "web.mail_draft", browser.draft)
                runner._registry = registry
                book = ledger("job")
                logging.getLogger("voxling").addHandler(tap)
                browser.t0 = started = time.perf_counter()
                call = {"count": args.count, "url": "https://news.example.com/"}
                out = await runner.call("web.articles_to_docs", call, mode="background")
                asked = out.get("status") == "asking"
                asked_s = time.perf_counter() - started
                if asked:  # the user answers "on the desktop" after as long as it takes to hear and say it
                    await asyncio.sleep(args.answer_after)
                    runner.drafts.save.hear("On the desktop.")
                    out = await runner.call("web.articles_to_docs", call, mode="background")
                docs_s = time.perf_counter() - started
                files = [p for p in (runner.home / "Desktop").glob("*.docx") if not p.name.startswith("~")]
                usd_docs = usd(book)
                row: dict[str, Any] = {
                    "model": spec, "rep": rep, "status": out.get("status"), "verified": out.get("verified"),
                    "documents": len(files), "docs_s": round(docs_s, 2), "asked_where": asked,
                    "asked_at_s": round(asked_s, 2) if asked else None, "usd_docs": usd_docs,
                    "steps": browser.calls[:], "lines": tap.lines[:]}
                if asked:
                    row["after_answer_s"] = round(docs_s - asked_s - args.answer_after, 2)
                if not args.no_mail and out.get("status") == "done":
                    tap.lines.clear()
                    runner.drafts = DraftTracker(MAIL)
                    paths = [str(p) for p in out.get("data", {}).get("paths") or files]
                    mail_started = time.perf_counter()
                    mail = await runner.call("web.mail_with_files", {"service": "gmail", "attachments": paths,
                                                                     "summary": True}, mode="background")
                    row["mail_status"] = mail.get("status")
                    row["mail_s"] = round(time.perf_counter() - mail_started, 2)  # all of it is before the draft opens
                    row["mail_body_words"] = len(browser.drafts[-1]["body"].split()) if browser.drafts else 0
                    row["mail_attached"] = len(browser.drafts[-1]["attachments"]) if browser.drafts else 0
                    row["mail_body"] = browser.drafts[-1]["body"] if browser.drafts else ""
                    row["usd_mail"] = round(usd(book) - usd_docs, 5)
                    row["mail_lines"] = tap.lines[:]
                row["word_used"] = bool(args.through_word) or bool(getattr(layer, "created", None))
                rows.append(row)
                print(json.dumps({k: v for k, v in row.items() if k not in ("lines", "mail_lines", "mail_body", "steps")}),
                      flush=True)
                for line in row["lines"] + row.get("mail_lines", []):
                    print("   ", line, flush=True)
            finally:
                logging.getLogger("voxling").removeHandler(tap)
                web_read.WINDOWS = windows
                layer.shutdown()
                office.use_com_layer(before)
    return rows


class Tap(logging.Handler):
    """The log lines that time the job's parts (counts and timings only)."""

    KEEP = re.compile(r"summar|count check|done in|web\.articles_to_docs|web\.mail_with_files|office\.word_many|kept|"
                      r"meanwhile|place", re.I)

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if self.KEEP.search(text):
            self.lines.append(text[:200])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("part", choices=("summaries", "kinds", "word", "job"))
    p.add_argument("--only", default="", help="kinds: arabic, sheet, file (comma separated)")
    p.add_argument("--models", default="gemini:gemini-4-hydrogen")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--count", type=int, default=6)
    p.add_argument("--effort", default=None)
    p.add_argument("--tokens", type=int, default=None)
    p.add_argument("--at-once", type=int, default=None)
    p.add_argument("--language", default="en")
    p.add_argument("--through-word", action="store_true",
                   help="word, job: documents are made (and read) in a hidden Word of its own")
    p.add_argument("--no-place", action="store_true", help="job: the request names no place, so it is asked")
    p.add_argument("--answer-after", type=float, default=6.0, help="job: seconds until the user's answer is heard")
    p.add_argument("--no-mail", action="store_true")
    p.add_argument("--out", default="")
    p.add_argument("--log", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("voxling").setLevel(logging.INFO)
    for handler in logging.root.handlers:
        handler.setLevel(logging.INFO if args.log else logging.WARNING)
    load_all()
    rows = asyncio.run({"summaries": summaries, "kinds": kinds, "word": word, "job": job}[args.part](args))
    if args.out:
        Path(args.out).write_text(json.dumps({"part": args.part, "runs": rows}, indent=1, ensure_ascii=False),
                                  encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
