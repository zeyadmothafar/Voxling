"""What is there at the end of a job, compared with the whole request.

22 Dec 2026, three jobs of one afternoon did all they were asked and said they had not: a doubt one step left behind
(a pie judged by the words about the bar charts, five of six documents in the first pass) outlived the steps that
settled it, and a repeated step refused because its result was there already was told as a failure.

``look`` takes the finished steps of a job and answers three questions once, at the end:

* **What is there** (``there``): what the steps made, and the charts and files read again now.
* **What is missing** (``missing``): the things the request counts or describes (documents, tabs, the set of charts)
  that are not there. The user's own words are counted first, the job's text only where they leave it open; things the
  request only uses ("attach the six documents") are not things to make, and files attached to a draft are there.
* **What can be made now** (``todo``): the calls that make exactly what is missing, from the texts and pages the job already
  has (``one_each``). The worker runs them before it ends (23 Dec 2026: "five are missing" was told instead).
* **What stays open** (``doubts``, ``failed``): changes nothing could confirm, and changes that did not take. A step's
  doubt is dropped when a later step of its kind did the same thing and read it back, or when it is read back now
  (``READERS``: files, windows, tabs, settings, cells, charts, a mail draft).

Proof is what counts, never words: a doubt nobody can read back stays one, and a change that a reading shows is not
there stays not done. Readers only read. They bring nothing to the front, start nothing, and wait READ_S at most.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Awaitable, Callable, Iterable

from ..brain.evidence import skill_changes, skill_verdict
from ..core.consent import fold
from . import chart_wishes, counted, drawn, one_each
from .counted import items_asked, spread

log = logging.getLogger("voxling.skills.end")

READ_S = 4.0  # one reading, at most
ALL_S = 8.0  # all of them
CHARTS = frozenset({"office.excel_chart", "office.excel_chart_update", "office.excel_charts_arrange"})
# Steps of one family can make good what another of it left open, when they are about the same thing (``subjects``).
_FAMILY = {
    **{n: "charts" for n in CHARTS},
    **{n: "cells" for n in ("office.excel_new", "office.excel_fill", "office.excel_formula_column",
                            "office.excel_total_row", "office.excel_table", "office.excel_sort")},
    **{n: "words" for n in ("office.word_new", "office.word_many", "office.word_append", "office.word_rewrite",
                            "office.word_replace", "office.word_save", "office.excel_to_word", "web.articles_to_docs")},
    **{n: "mail" for n in ("web.mail_draft", "web.mail_attach", "web.mail_with_files", "web.email",
                           "office.outlook_draft")},
    **{n: "event" for n in ("office.calendar_event", "web.calendar", "office.calendar_check")},
    **{n: "tabs" for n in ("web.open", "web.search")},
    **{n: "files" for n in ("files.write", "files.write_code", "files.append", "files.create_folder", "files.copy",
                            "files.move", "files.rename", "files.zip", "files.unzip", "files.delete")},
    **{n: "shown" for n in ("files.open", "files.reveal", "apps.open", "apps.open_file_with", "apps.switch_to",
                            "office.word_open", "office.excel_open")},
    **{n: "volume" for n in ("system.volume_set", "system.volume_change", "system.mute")},
}
_WRITES = frozenset({"files.write", "files.write_code", "files.append", "files.zip", "images.generate", "draw.picture",
                     "clipboard.screenshot", "office.excel_save", "office.word_save", "office.ppt_save"})
_PLACES = frozenset({"files.create_folder", "files.copy", "files.move", "files.rename", "files.unzip"})
# No reading and no look at the screen tells whether these worked.
NOT_SEEN = frozenset({"command.run", "apps.install", "clipboard.set", "system.lock", "system.sleep", "system.shutdown",
                      "system.restart", "system.sign_out", "system.keep_awake", "system.do_not_disturb"})
_GAVE_UP = frozenset({"asking", "declined", "practice", "off", "unknown"})  # nothing was tried


@dataclass
class Step:
    """One finished call: a skill, act, check or screen_job, with its result as the model got it."""

    name: str
    args: dict[str, Any]
    out: dict[str, Any]
    said: str = ""  # the call's own sentence ("Save the active workbook to Desktop.")
    at: float = field(default_factory=time.time)

    @property
    def data(self) -> dict[str, Any]:
        d = self.out.get("data")
        return d if isinstance(d, dict) else {}

    @property
    def skill(self) -> bool:
        return "." in self.name

    @property
    def ok(self) -> bool:
        return self.out.get("ok", "error" not in self.out) is not False

    @property
    def there(self) -> bool:
        """Refused or skipped because what it makes is there already, as asked."""
        return bool(self.out.get("already_there"))

    @property
    def verdict(self) -> bool | None:
        """True: it read its change back. False: it changed something, or meant to, and nothing shows it. None: it
        changed nothing."""
        if self.there:
            return True
        if self.skill:
            return skill_verdict(self.out)
        if self.name == "screen_job":
            return True if self.ok and self.out.get("status") == "done" else None
        if self.name in ("act", "confirm"):  # clicks and keys went out, also those the user said yes to
            return False if self.ok else None
        return None

    @property
    def tried(self) -> bool:
        """It set out to change something and did not get there."""
        return (not self.ok and not self.there and not self.data.get("one_each") and (not self.skill or skill_changes(self.name))
                and self.name not in ("look", "find", "rules", "check")
                and str(self.out.get("status") or "") not in _GAVE_UP and "needs_confirmation" not in self.out)

    @property
    def words(self) -> str:
        text = " ".join((self.said or "").split()).strip()
        return (text or self.name).rstrip(".")[:110]


@dataclass
class EndState:
    there: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    short: list[str] = field(default_factory=list)  # the same by kind and number only ("documents 5 of 6"), for the log
    doubts: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)  # a change that a reading shows did not take
    stumbles: list[str] = field(default_factory=list)  # steps that did not work, and nothing shows it mattered
    settled: list[str] = field(default_factory=list)  # doubts dropped
    visible: list[str] = field(default_factory=list)  # the doubts a look at the window in front could settle
    matched: bool = False  # the request counts or describes things, and they are all there
    charts: list[dict[str, Any]] = field(default_factory=list)
    changed: bool = False  # something was made or changed
    cover: str = ""  # the last comparison in words: "yes", "no" (clearly not all of it) or "" (not clear, not asked)
    in_words: bool = False  # the job's end also tells the user something: an answer asked for is not missing here
    heard: list[str] = field(default_factory=list)  # what the user said while the job ran, maybe not for it (``JobWorker.add``)
    asked: list[str] = field(default_factory=list)  # the request and what was asked for on top of it meanwhile, in their words
    doubted: bool = False  # the job ended as not sure: what is there clearly did not cover the request, after one more try
    covered: bool = False  # what is there was compared with the whole request in words, and covers it (``LiveSession``)
    todo: list[tuple[str, dict[str, Any]]] = field(default_factory=list)  # the skill calls that make what is missing
    together: list[str] = field(default_factory=list)  # documents that hold several items, where each was to get its own
    rest_made: bool = False  # Voxling made what was missing itself, after the worker had called finish
    seconds: float = 0.0

    @property
    def complete(self) -> bool:
        """Everything the steps changed is proven, and nothing the request counts is missing."""
        return not (self.missing or self.doubts or self.failed)

    def text(self, limit: int = 900) -> str:
        """The end state in one paragraph: what is there, what is missing, what nobody could confirm."""
        parts = ["; ".join(self.there)] if self.there else []
        if self.missing:
            parts.append("Missing: " + "; ".join(self.missing))
        if self.failed:
            parts.append("Did not take: " + "; ".join(self.failed))
        if self.doubts:
            parts.append("Not confirmed: " + "; ".join(self.doubts))
        out = ". ".join(p.rstrip(".") for p in parts)
        return out if len(out) <= limit else out[: limit - 1] + "…"


# --------------------------------------------------------------------------- what a step is about


def _flat(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _paths(step: Step) -> list[str]:
    """The files a step's result says it made or changed."""
    d = step.data
    out = [str(x.get("path") or "") for x in d.get("documents") or [] if isinstance(x, dict)]
    for key in ("path", "folder" if step.name == "files.unzip" else "", "zip", "saved_to"):
        if key and isinstance(d.get(key), str):
            out.append(d[key])
    out += [str(p) for p in d.get("paths") or [] if isinstance(p, str)]
    return list(dict.fromkeys(p for p in out if p))


def _urls(step: Step) -> list[str]:
    d, out = step.data, []
    out += [str(u) for u in d.get("urls") or [] if isinstance(u, str)]
    out += [str(d["url"])] if isinstance(d.get("url"), str) else []
    if isinstance(d.get("opened"), dict) and d["opened"].get("url"):
        out.append(str(d["opened"]["url"]))
    if "tabs_verified" in d:
        out += [str(x.get("url") or "") for x in d.get("links") or [] if isinstance(x, dict)]
    return list(dict.fromkeys(u for u in out if u))


def subjects(step: Step) -> set[str]:
    """What the step is about, as keys two steps can share; empty when it does not say."""
    a, d, family = step.args, step.data, _FAMILY.get(step.name, step.name)
    keys = {"file:" + _flat(p) for p in _paths(step)}
    if step.name.startswith("files."):
        keys |= {"file:" + _flat(a[k]) for k in ("path", "to") if isinstance(a.get(k), str)}
    if family == "words":
        keys |= {"doc:" + _flat(x) for x in (d.get("document"), a.get("title"), a.get("document")) if x}
        keys |= {"doc:" + _flat(x.get("title")) for x in a.get("documents") or [] if isinstance(x, dict) and x.get("title")}
    elif family == "cells":
        keys.add(f"cells:{_flat(d.get('range') or a.get('range') or a.get('start') or a.get('column') or step.name)}")
    elif family == "event":
        keys.add("event:" + _flat(d.get("title") or a.get("title")))
    elif family == "mail":
        keys.add("mail")
    elif family == "tabs":
        keys |= {"tab:" + _flat(u).rstrip("/") for u in _urls(step)}
        keys |= {"tab:" + _flat(u).rstrip("/") for u in [a.get("url"), *(a.get("urls") or [])] if isinstance(u, str) and u}
    elif family == "shown":
        keys |= {"shown:" + _flat(PureWindowsPath(str(a.get(k))).stem) for k in ("name", "path", "target") if a.get(k)}
    elif family == "charts":
        keys |= {"chart:" + _flat(c.get("chart")) for c in d.get("charts") or [] if isinstance(c, dict)}
    elif not keys:
        keys.add(family)
    return {k for k in keys if not k.endswith(":")}


def _deletes(step: Step) -> bool:
    return step.name in ("office.calendar_event", "web.calendar") and step.args.get("action") == "delete"


def _did_for(job: Step, earlier: Step) -> bool:
    """A screen job did the deletion that this step of the calendar skill could not (it handed it over): the same event, by
    its name and start. 23 Dec 2026: the event was gone, and the end still said that deleting it did not take."""
    s = job.out.get("settles")
    if not isinstance(s, dict) or job.verdict is not True or earlier.name != s.get("skill") or not _deletes(earlier):
        return False
    title, start = earlier.data.get("title") or earlier.args.get("title"), str(earlier.data.get("start") or "")
    return bool(title) and fold(title) == s.get("title") and start in ("", s.get("start"))


def settle_with(end: EndState, later: list[Step], earlier: list[Step]) -> None:
    """What came after the look at the end did, or found done, some of what it lists as open: that is settled."""
    for s in earlier:
        if any(_made_good(x, s) for x in later):
            for lines in (end.failed, end.doubts, end.visible, end.stumbles):
                kept = [x for x in lines if x != s.words and not x.startswith(s.words + ": ")]
                if len(kept) != len(lines):
                    lines[:] = kept
                    end.settled += [s.words] if s.words not in end.settled else []


def _made_good(later: Step, earlier: Step) -> bool:
    """``later`` did, and read back, what ``earlier`` left open."""
    if later.name == "screen_job" and _did_for(later, earlier):
        return True
    if _FAMILY.get(later.name, later.name) != _FAMILY.get(earlier.name, earlier.name):
        return False
    if later.name == earlier.name and json.dumps(later.args, sort_keys=True, default=str) == json.dumps(
            earlier.args, sort_keys=True, default=str):
        return True
    away = _deletes(earlier)
    if later.name == "office.calendar_check":
        if later.data.get("found") is not (not away):  # found: it was made, and it was not deleted
            return False
    elif _deletes(later) != away:
        return False  # making an event of that name says nothing about deleting one
    a, b = subjects(later), subjects(earlier)
    if later.name == earlier.name == "web.articles_to_docs":  # the same job again makes only what was missing
        return not later.data.get("missing")
    return not b or bool(a & b)


# --------------------------------------------------------------------------- reading it again


def _exists(path: str) -> bool:
    try:
        return Path(path).exists()
    except OSError:
        return False


def _changed_at(path: str) -> float:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


# Tests and the benches replace these: they read the disk and the open apps.
EXISTS: Callable[[str], bool] = _exists
CHANGED_AT: Callable[[str], float] = _changed_at


async def _read_files(step: Step, _call: Any, since: float) -> bool | None:
    paths = _paths(step)
    d = step.data
    if not paths or d.get("failed") or d.get("opened") is False or d.get("copied") is False:
        return None  # it is about more than the file
    if step.name == "files.delete":
        return not any(EXISTS(p) for p in paths)
    if not all(EXISTS(p) for p in paths):
        return False
    if step.name in _WRITES and any(CHANGED_AT(p) < since - 2.0 for p in paths):
        return None  # there, but from before
    return True


def _names_window(name: str, window: dict[str, Any]) -> bool:
    shown = _flat(f"{window.get('app')} {window.get('title')}")
    words = [w for w in re.split(r"[^\w]+", _flat(name)) if len(w) > 2 and w not in ("the", "app", "microsoft", "google")]
    return bool(words) and all(w in shown for w in words)


async def _read_windows(step: Step, call: Any, _since: float) -> bool | None:
    if step.name == "files.open" and step.data.get("kind") == "folder":
        # A window with the folder's name in its title may show another folder of that name, or be a web page.
        from . import files

        return True if await asyncio.to_thread(files.folder_is_shown, str(step.data.get("path") or "")) else None
    out = await call("apps.list", {})
    if out is None or not out.ok or not isinstance(out.data.get("windows"), list):
        return None  # the windows could not be read: "not in the list" says nothing
    windows = [w for w in out.data["windows"] if isinstance(w, dict)]
    if step.name == "apps.close":
        app = _flat(step.data.get("app"))
        return None if not app else not any(_flat(w.get("app")) == app for w in windows)
    if step.name == "apps.open":
        names = [str(step.args.get("name") or ""), str(step.data.get("app") or "")]
    else:
        names = [PureWindowsPath(str(step.data.get("path") or step.args.get("path") or "")).stem]
    return True if any(_names_window(n, w) for n in names if n for w in windows) else None


async def _read_volume(step: Step, call: Any, _since: float) -> bool | None:
    out = await call("system.volume_get", {})
    now = out.data if out is not None else {}
    if step.name == "system.mute":
        return None if "muted" not in now else bool(now["muted"]) == bool(step.args.get("muted", True))
    want = step.args.get("level") if step.name == "system.volume_set" else step.data.get("level")
    if not isinstance(want, (int, float)) or not isinstance(now.get("level"), (int, float)):
        return None
    return abs(now["level"] - want) <= 1


async def _read_brightness(step: Step, call: Any, _since: float) -> bool | None:
    out = await call("system.brightness_get", {})
    levels = [d.get("level") for d in (out.data if out is not None else {}).get("displays") or [] if isinstance(d, dict)]
    want = step.args.get("level", step.data.get("level"))
    if not isinstance(want, (int, float)) or not levels or not all(isinstance(x, (int, float)) for x in levels):
        return None
    return all(abs(x - want) <= 2 for x in levels)


async def _read_playing(step: Step, call: Any, _since: float) -> bool | None:
    out = await call("media.now_playing", {})
    status = _flat((out.data if out is not None else {}).get("status"))
    if not status:
        return None
    if step.name == "media.play":
        return status == "playing"
    return status != "playing" if step.name in ("media.pause", "media.stop") else None


async def _read_tabs(step: Step, _call: Any, _since: float) -> bool | None:
    from . import web

    urls, key = _urls(step), str(step.data.get("browser") or "").lower()
    if not urls or not key:
        return None
    names = await asyncio.to_thread(web.TABS, key)
    if not names:
        return None
    return True if all(any(web._shows(n, u, urls) for n in names) for u in urls) else None


async def _read_chain(step: Step, _call: Any, _since: float) -> bool | None:
    """A whole job in one call: the parts its own result says nobody read back ("Not read back: web.open")."""
    from . import web

    unread = re.match(r"Not read back: ([\w., ]+?)\. ", str(step.data.get("unconfirmed") or "") + " ")
    parts = {p.strip() for p in unread.group(1).split(",")} if unread else set()
    if not parts:
        return None
    if parts & set(_FAMILY) - {"web.open"}:
        if not all(_FAMILY.get(p) == "words" for p in parts - {"web.open"}):
            return None
        paths = _paths(step)
        if not paths or not all(EXISTS(p) for p in paths):
            return None
    elif parts != {"web.open"}:
        return None
    if "web.open" not in parts:
        return True
    urls = _urls(step)
    names: list[str] = []
    for key in ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi"):
        names += await asyncio.to_thread(web.TABS, key) or []
    return True if urls and all(any(web._shows(n, u, urls) for n in names) for u in urls) else None


async def _read_mail(step: Step, call: Any, _since: float) -> bool | None:
    from .webmail import _draft_misses

    a = step.args
    if a.get("edit") or not (a.get("subject") or a.get("body")):
        return None
    service = _flat(a.get("service"))
    out = await call("web.mail_read", {"service": service} if service else {})
    if out is None or not out.ok:
        return None
    to = a.get("to") if isinstance(a.get("to"), list) else [a["to"]] if a.get("to") else []
    shown = _flat([out.data.get("to"), out.data.get("recipients_shown")])
    files = a.get("attachments") or []
    if any(_flat(x) not in shown for x in to) or len(out.data.get("attachments") or []) < len(files):
        return None
    return True if not _draft_misses(a, out.data) else None


async def _read_cells(step: Step, call: Any, _since: float) -> bool | None:
    """The cells a fill wrote, against the values it was given."""
    from .office import _cell_holds

    rows = step.args.get("values")
    cells, book = step.data.get("range"), step.data.get("workbook")
    if not isinstance(rows, list) or not rows or not cells or not book:
        return None
    ask = {"range": cells, "workbook": book, **({"sheet": step.data["sheet"]} if step.data.get("sheet") else {})}
    out = await call("office.excel_read", ask)
    got = (out.data if out is not None and out.ok else {}).get("values")
    if not isinstance(got, list):
        return None
    sure = True
    for want, have in zip(rows, got):
        if not isinstance(want, list) or not isinstance(have, list):
            return None
        for x, y in zip(want, have):
            holds = _cell_holds(x, y)
            if holds is False:
                return False
            sure = sure and holds is not None
    return True if sure and len(got) >= len(rows) else None


Reader = Callable[[Step, Any, float], Awaitable["bool | None"]]
READERS: dict[str, Reader] = {
    **{n: _read_files for n in _WRITES | _PLACES | {"files.delete"}},
    **{n: _read_windows for n in ("apps.open", "apps.open_file_with", "apps.close", "files.open", "files.reveal",
                                  "office.word_open", "office.excel_open")},
    **{n: _read_volume for n in ("system.volume_set", "system.volume_change", "system.mute")},
    "system.brightness_set": _read_brightness,
    **{n: _read_playing for n in ("media.play", "media.pause", "media.stop")},
    "web.open": _read_tabs, "web.search": _read_tabs,
    "web.mail_draft": _read_mail,
    **{n: _read_chain for n in ("web.articles_to_docs", "office.excel_to_word", "office.word_many")},
    "office.excel_new": _read_cells, "office.excel_fill": _read_cells,
}


async def read_again(step: Step, call: Any, since: float) -> bool | None:
    """Is what the step made there now? True, False (a reading shows it is not), or None (nobody can tell)."""
    reader = READERS.get(step.name)
    if reader is None:
        return None
    try:
        return await asyncio.wait_for(reader(step, call, since), READ_S)
    except Exception as exc:  # noqa: BLE001 - a reading that fails proves nothing
        log.info("end of the job: %s could not be read back (%s)", step.name, type(exc).__name__)
        return None


# --------------------------------------------------------------------------- compared with the request


async def _charts_now(steps: list[Step]) -> tuple[list[dict[str, Any]], bool]:
    """(the charts these steps made or changed, as they are now; they were read from the sheet now)."""
    from . import office

    last: dict[tuple[str, str, str], dict[str, Any]] = {}
    for s in steps:
        if s.name not in CHARTS or not (s.ok or s.there):
            continue
        book, sheet = str(s.data.get("workbook") or ""), str(s.data.get("sheet") or "")
        rows = [c for c in s.data.get("charts") or [] if isinstance(c, dict)] or (
            [{"chart": s.data["chart"], "series": s.data.get("series") or []}] if s.data.get("chart") else [])
        for c in rows:
            key = (book, sheet, str(c.get("chart") or ""))
            old = last.get(key, {})
            kind = c.get("type") or (s.data.get("type") if s.name == "office.excel_chart" else s.args.get("type")) \
                or old.get("type")
            names = [x.get("name") if isinstance(x, dict) else x for x in c.get("series") or []] or old.get("series") or []
            last[key] = {"workbook": book, "sheet": sheet, "chart": key[2], "type": kind or "", "series": names,
                         "title": c.get("title") or ""}
    if not last:
        return [], False
    out, read = [], True
    for book, sheet in dict.fromkeys((k[0], k[1]) for k in last):
        mine = {k[2]: v for k, v in last.items() if k[:2] == (book, sheet)}
        try:
            now = await asyncio.wait_for(office.charts_there(book, sheet), READ_S)
        except Exception:  # noqa: BLE001 - can't tell: what the steps read back stands
            now = None
        if now is None:
            read = False
            out += mine.values()
            continue
        out += [{**mine[c["chart"]], **{k: v for k, v in c.items() if v}} for c in now if c["chart"] in mine]
    return out, read


def _opaque(step: Step, kind: str = "") -> bool:
    """It may have made things no result tells: on the screen, in a connected app, or not at all (Practice)."""
    if kind == "tabs" and step.name == "web.articles_to_docs" and step.ok and "tabs_verified" not in step.data:
        return step.args.get("open_tabs", True) is not False
    if kind == "documents" and step.name in ("web.articles_to_docs", "office.word_many") and step.ok:
        return not {"documents", "paths", "pages"} & set(step.data)
    return (step.name in ("screen_job", "act", "confirm", "office.do", "command.run") or step.name.startswith("mcp.")
            or step.out.get("status") == "practice")


async def _sheets_there(steps: list[Step], call: Any) -> int | None:
    """How many sheets the workbooks of these steps have now. A workbook gets sheets in ways no step tells, so Excel is asked;
    None when it can't say."""
    books = {_flat(s.data.get("workbook")) for s in steps if s.name.startswith("office.excel_") and s.ok} - {""}
    if not books or call is None:
        return None
    try:
        out = await asyncio.wait_for(call("office.excel_list", {}), READ_S)
    except Exception:  # noqa: BLE001 - can't tell
        return None
    rows = (out.data if out is not None and out.ok else {}).get("workbooks") or []
    found = [len(b.get("sheets") or []) for b in rows if isinstance(b, dict) and _flat(b.get("name")) in books]
    return sum(found) if found else None


@dataclass
class _Counted:
    """What a request counts, compared with what the steps made."""

    missing: list[str] = field(default_factory=list)
    short: list[str] = field(default_factory=list)
    all_there: bool = False
    together: list[str] = field(default_factory=list)
    todo: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


ALL_IN_ONE = "one document for all"  # in the log


def _names(rows: list[str], why: str = "") -> str:
    return _clip("; ".join(rows), 420) + (f" ({why})" if why else "")


def _documents(steps: list[Step], n: int, how: counted.Spread, words: str, job: str, theirs: bool = True) -> _Counted | None:
    """The documents of a request that asks for ``n``; None when these steps were not about them. ``theirs``: the user's own
    words ask for them, not only the job's text."""
    items = one_each.known_items(steps).of(n)
    each = how.kind == counted.EACH
    there = [d for d in one_each.made(steps, items if each else [], n if each else 0, words)
             if not re.match(r"^(?:[A-Za-z]:|\\\\)", d.path) or EXISTS(d.path)]
    own = [d for d in there if not d.several]
    out = _Counted(together=[d.path for d in there if d.several])
    held = any(s.data.get("one_each") for s in steps)
    if not there and not held and not (counted.speaks_of("documents", job) and not any(_opaque(s, "documents") for s in steps)):
        return None
    if not there and not held and len(one_each.used(steps, read=not theirs)) >= n:
        out.all_there = not how.also_one  # none was made here: the ones that were attached or changed are the ones meant
        out.missing += [] if out.all_there else ["the one Word document that holds all of them together"]
        out.short += [] if out.all_there else [ALL_IN_ONE]
        return out
    if len(own) >= n:
        if how.also_one and not out.together:
            out.missing.append("the one Word document that holds all of them together")
            out.short.append(ALL_IN_ONE)
        out.all_there = not out.missing
        return out
    short = n - len(own)
    if not any(str(s.out.get("status")) in ("declined", "denied", "off", "practice") and _FAMILY.get(s.name) == "words" for s in steps):
        out.todo = one_each.documents_todo(steps, n, words, EXISTS) if each else []
    why = one_each.why_missing(steps, items, own, short)
    out.missing.append(f"{short} of the {n} Word documents" + (f": {_names(why)}" if why else ""))
    out.short.append(f"documents {short} of {n}")
    if how.also_one and not out.together:
        out.missing.append("the one Word document that holds all of them together")
        out.short.append(ALL_IN_ONE)
    return out


def _count_missing(asked: dict[str, int], steps: list[Step], how: counted.Spread, words: str, job: str,
                   read: dict[str, int], theirs: bool = True) -> _Counted:
    """What the request counts (six documents, six tabs) and these steps did not make, and the calls that make it. ``read``:
    how many there are of a kind that was counted by reading it now."""
    from .runner import _COUNTED, _made_keys

    out, known = _Counted(), False
    have: dict[str, dict[str, str]] = {}  # kind -> {flat key: as it was given}
    fronts = one_each.known_items(steps).fronts
    for s in steps:
        if not s.ok and not s.there:
            continue
        for kind in asked:
            if kind not in _COUNTED or kind == "documents":
                continue
            keys = _made_keys(kind, s.name, s.data, s.args)
            if s.name == "web.articles_to_docs":
                keys = _urls(s) if kind == "tabs" else []
                if kind in ("summaries", "stories"):
                    keys = [f"page {i}" for i in range(int(s.data.get("read") or s.data.get("made") or 0))]
            have.setdefault(kind, {}).update({_flat(k): str(k) for k in keys})
    docs = _documents(steps, asked["documents"], how, words, job, theirs) if asked.get("documents") else None
    if docs is not None:
        known = True
        out.missing, out.short, out.together, out.todo = docs.missing, docs.short, docs.together, docs.todo
    for kind, n in asked.items():
        if kind not in _COUNTED or kind == "documents" or kind in ("summaries", "stories") and docs is not None:
            continue  # a document of each: it says itself which one could not be read
        keys = list((have.get(kind) or {}).values())
        if kind == "tabs":  # the page the links are on is not one of them
            keys = [k for k in keys if one_each.key(k) not in fronts]
        if not keys and (kind in ("summaries", "stories") or not counted.speaks_of(kind, job) or any(_opaque(s, kind) for s in steps)):
            continue  # not what these steps were about
        known, there = True, read.get(kind, len(keys))
        if there < n:
            out.missing.append(f"{n - there} of the {n} {_COUNTED[kind][0]}")
            out.short.append(f"{kind} {n - there} of {n}")
            if kind == "tabs":
                out.todo += one_each.tabs_todo(steps, n, keys)
    out.all_there = known and not out.missing
    return out


def _on_screen(step: Step) -> str:
    """A finished screen job in words: what it was asked, and what its own look at the screen saw. (22 Dec 2026: only its
    bare name stood here, so a finished job never counted as finished, and an expense was added twice.)"""
    asked = _clip(step.args.get("text") or step.args.get("job"), 200).rstrip(".")
    saw = " ".join(str(step.out.get("result") or step.out.get("summary") or "").split())
    saw = _clip(saw.partition("checked the screen: ")[2] or saw, 200).rstrip(".")
    done = f"done in the window, and checked on the screen: {asked}" if asked else "done in the window, and checked"
    return done if not saw or asked and asked[:80] in saw else f"{done} (seen there: {saw})"


def _in_office(step: Step) -> str:
    """What ``office.do`` changed: its own sentence only counts the steps ("Ran all 1 steps in Excel"), and a header made
    bold with it was taken for not done (22 Dec 2026). "" when it only read."""
    ran = step.data.get("steps")
    if isinstance(ran, list):
        did = [f"{e['set']} = {_clip(e.get('now', e.get('to')), 40)}" if e.get("set") else str(e.get("did") or "")
               for e in ran if isinstance(e, dict)]
    else:
        did = [str(x) for x in step.args.get("steps") or [] if isinstance(x, str)]
    did = [x for x in did if x]
    app = {"powerpoint": "PowerPoint"}.get(str(step.args.get("app") or "").lower(), str(step.args.get("app") or "Office").capitalize())
    return _clip(f"changed in {app}: " + "; ".join(did), 400) if did else ""


def _made(steps: list[Step], charts: list[dict[str, Any]], open_: list[Step], together: Iterable[str] = ()) -> list[str]:
    """What the steps made and proved, in short lines. ``together``: documents that hold several of the things that each were
    to get their own: told apart, so nobody takes one for a missing one, and nobody forgets it is there."""
    apart = {_flat(p) for p in together}
    docs: dict[str, str] = {}
    folders: list[str] = []
    tabs: dict[str, None] = {}
    out: list[str] = []
    for s in steps:
        if s.verdict is not True and not (s.ok and s.data and (s.name in CHARTS or s.name == "web.articles_to_docs")) \
                or any(s is o for o in open_):
            continue
        family = _FAMILY.get(s.name, "")
        if s.name in CHARTS and charts:  # told below, from the charts themselves; without them its own sentence tells it
            continue
        paths = _paths(s)
        if family == "words" and paths:
            for p in paths:
                if EXISTS(p) and _flat(p) not in apart:
                    docs[_flat(p)] = PureWindowsPath(p).stem
                    folder = PureWindowsPath(p).parent.name
                    folders += [folder] if folder and folder not in folders else []
            for u in _urls(s):
                tabs[u] = None
            continue
        if family == "tabs" and _urls(s):
            tabs.update(dict.fromkeys(_urls(s)))
            continue
        if family == "mail":
            a = s.args
            mail = s.data.get("email") if isinstance(s.data.get("email"), dict) else {}
            files = mail.get("attachments") or s.data.get("attached") or s.data.get("attachments") or a.get("attachments") or []
            files = [PureWindowsPath(str(f)).name for f in files] if isinstance(files, list) else []
            to = a.get("to") if isinstance(a.get("to"), str) else ", ".join(map(str, a.get("to") or []))
            line = f"an email draft{' to ' + to if to else ''}"
            line += f", subject '{_clip(a.get('subject') or mail.get('subject'), 60)}'" if a.get("subject") or mail.get("subject") else ""
            line += f", with {len(files)} file{'s' if len(files) != 1 else ''} attached ({_clip(', '.join(files), 160)})" if files else ""
            out = [x for x in out if not x.startswith("an email draft")] + [line + " (not sent)"]
            continue
        if s.name == "screen_job":
            line = _on_screen(s)
        elif s.name == "draw.picture" and s.data.get("picture"):
            live = s.data.get("live") if isinstance(s.data.get("live"), dict) else {}
            line = f"a picture{' in Paint' if s.data.get('drawn_in_paint') or s.data.get('opened') else ''}: {s.data['picture']}" + (
                "; Paint's canvas was looked at and shows just that" if live.get("canvas_as_planned") is True else "")
        elif s.name == "office.do" and _in_office(s):
            line = _in_office(s)
        else:
            line = _clip(re.split(r"(?<=[.!?])\s", " ".join(str(s.out.get("summary") or s.words).split()), maxsplit=1)[0], 170)
        if s.there:
            line = _clip(s.words, 120)
        if line and line not in out:
            out.append(line.rstrip("."))
    if docs:
        names = "; ".join(docs.values())
        out.append(f"{len(docs)} Word document{'s' if len(docs) != 1 else ''}"
                   + (f" in {', '.join(folders[:2])}" if folders else "") + f" ({_clip(names, 320)})")
    for p in together:
        name, folder = PureWindowsPath(p).stem, PureWindowsPath(p).parent.name
        out.append(f"besides those, one Word document that holds several of them together, kept ({_clip(name, 80)}"
                   + (f" in {folder})" if folder else ")"))
    if tabs:
        hosts = list(dict.fromkeys(re.sub(r"^https?://(?:www\.)?([^/]+).*$", r"\1", u) for u in tabs))
        out.append(f"{len(tabs)} page{'s' if len(tabs) != 1 else ''} open in tabs ({_clip(', '.join(hosts), 120)})")
    if charts:
        where = list(dict.fromkeys(str(c.get("sheet") or "") for c in charts if c.get("sheet")))
        out.append(f"{len(charts)} chart{'s' if len(charts) != 1 else ''}"
                   + (f" on {', '.join(where[:3])}" if where else "") + ": " + ", ".join(chart_wishes.line(c) for c in charts))
    return out


def _clip(text: Any, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def made(steps: Iterable[Step]) -> list[str]:
    """What the steps made, from their own results (no reading): for the check of whether a request is finished."""
    steps = list(steps)
    last: list[dict[str, Any]] = []
    for s in steps:
        if s.name in CHARTS and (s.ok or s.there):
            for c in s.data.get("charts") or []:
                if isinstance(c, dict):
                    last = [x for x in last if x.get("chart") != c.get("chart")]
                    last.append({"type": c.get("type") or s.data.get("type"), "sheet": s.data.get("sheet"), **c})
    return _made(steps, last, [])


async def look(steps: Iterable[Step], *, request: str = "", also: str = "", call: Any = None, since: float = 0.0,
               asked: dict[str, int] | None = None, how: counted.Spread | None = None,
               lines: Iterable[str] = ()) -> EndState:
    """The end state of a job. ``request``: the user's words; ``also``: the job's own text, when the words are not
    all of it. ``call(name, args)`` runs a skill that only reads (``SkillRunner.read_only``); None: nothing is read
    again, and the steps' own results decide. ``asked`` and ``how``: the counts of the request where the user changed them on
    the way (``DraftTracker``); its words in one piece do not tell which came last. ``lines``: what they said, one by one."""
    started = time.monotonic()
    steps = list(steps)
    open_: list[Step] = []
    out = EndState()
    for s in steps:
        if s.name == "check":
            if s.ok and s.out.get("answer") == "yes":  # it saw the request done: that proves what came before
                out.settled += [o.words for o in open_ if o.verdict is False and o.ok]
                open_ = [o for o in open_ if not (o.verdict is False and o.ok)]
            continue
        verdict = s.verdict
        looked = s.name == "office.calendar_check" and isinstance(s.data.get("found"), bool)
        out.changed = out.changed or verdict is not None
        if verdict is True or looked:
            done = [o for o in open_ if _made_good(s, o)]
            out.settled += [o.words for o in done]
            open_ = [o for o in open_ if not any(o is d for d in done)]
        elif verdict is False or s.tried:
            open_.append(s)
    until = started + ALL_S
    wanted = chart_wishes.wishes(request) or chart_wishes.wishes(also)
    asked = items_asked(request) if asked is None else asked
    how = spread(request) if how is None else how
    theirs = bool(asked.get("documents")) or bool(how)
    if not asked or not how:  # their words leave it open: the job's text, for what they did not speak of as there already
        job_asked, job_how = counted.from_job(request, also)
        asked, how = asked or job_asked, how or job_how
    if how.kind == counted.ONE:
        asked = {k: v for k, v in asked.items() if k != "documents"}
    out.charts, _read = await _charts_now(steps) if call is not None else ([], False)
    if not out.charts:
        out.charts = [c for s in steps if s.name in CHARTS and (s.ok or s.there) for c in (
            {"type": s.data.get("type"), "sheet": s.data.get("sheet"), **c} for c in s.data.get("charts") or []
            if isinstance(c, dict))]
    left: list[Step] = []
    for s in open_:
        there: bool | None = None
        if s.name in CHARTS and s.ok and wanted and out.charts and s.data.get("unconfirmed") is not None \
                and not s.data.get("not_changed") and not s.data.get("problems"):
            there = not chart_wishes.missing(wanted, out.charts) or None  # the whole set decides, below
        elif s.name == "web.articles_to_docs" and s.ok and s.data.get("missing"):
            continue  # how many are missing is counted below, by what is on the disk
        elif call is not None and s.verdict is False and time.monotonic() < until:
            there = await read_again(s, call, since or (steps[0].at - 60.0))
        if there is True:
            out.settled.append(s.words)
        else:
            left.append(s)
    for s in left:
        if s.verdict is False and not s.ok:  # read back, and not there
            out.failed.append(f"{s.words}: {_clip(_why(s), 140)}")
        elif s.verdict is False:
            out.doubts.append(s.words)
            if s.name not in NOT_SEEN and not s.name.startswith("mcp."):
                out.visible.append(s.words)
        else:
            out.stumbles.append(f"{s.words}: {_clip(_why(s), 140)}")
    read: dict[str, int] = {}
    if asked.get("sheets"):
        n = await _sheets_there(steps, call)
        asked, read = (asked, {"sheets": n}) if n is not None else ({k: v for k, v in asked.items() if k != "sheets"}, {})
    count = _count_missing(asked, steps, how, request or also, also or request, read, theirs)
    if any(s.name == "web.articles_to_docs" and s.data.get("missing") for s in open_) and not asked.get("documents"):
        last = [s for s in steps if s.name == "web.articles_to_docs"][-1]
        count.missing.append(f"{last.data.get('missing')} of the {last.data.get('asked')} Word documents")
        count.short.append(f"documents {last.data.get('missing')} of {last.data.get('asked')}")
    out.missing += count.missing
    out.short += count.short
    out.matched, out.todo, out.together = count.all_there, count.todo, count.together
    picture = next((s for s in reversed(steps) if s.name == "draw.picture" and s.ok), None)
    if picture is not None:  # its numbers and colours, against the user's words (or the job's, where those count nothing)
        asked_for = drawn.wish(request) or drawn.wish(also)
        try:
            unlike = await asyncio.to_thread(drawn.problems, picture.args, asked_for)
        except Exception as exc:  # noqa: BLE001 - not compared
            log.info("end of the job: the picture could not be compared with the request (%s)", type(exc).__name__)
            unlike = []
        out.missing += [f"in the picture, {x}" for x in unlike]
        out.short += [f"picture {len(unlike)}"] if unlike else []
        out.matched = (out.matched or bool(asked_for)) and not out.missing
    if wanted and out.charts:
        gone = chart_wishes.missing(wanted, out.charts)
        out.missing += gone
        out.short += [f"charts {len(gone)}"] if gone else []
        out.matched = (out.matched or not count.missing) and not out.missing
        out.todo += [("office.excel_chart", args) for args in chart_wishes.to_add(wanted, out.charts)] if gone else []
        if gone:  # said once, as what is missing
            out.doubts = [d for d in out.doubts if not any(s.words == d and s.name in CHARTS for s in left)]
            out.visible = [d for d in out.visible if d in out.doubts]
    _deck_pictures(out, steps, request, also, lines)
    out.there = _made(steps, out.charts, left, out.together)
    out.seconds = time.monotonic() - started
    log.info("end of the job: %d there, %d missing, %d not confirmed, %d did not take, %d settled, %.0f ms%s",
             len(out.there), len(out.missing), len(out.doubts), len(out.failed), len(out.settled), out.seconds * 1000,
             f"; missing: {', '.join(out.short)}" if out.short else "")
    return out


DECKS = ("office.ppt_new", "office.ppt_update")
_LAYOUT_SAID = {"poster": "filling the slide with the slide's words inside the picture",
                "full": "filling the whole slide", "beside": "beside the text"}


def _deck_pictures(out: EndState, steps: list[Step], request: str, also: str, lines: Iterable[str] = ()) -> None:
    """A deck's pictures against the user's words: "the text inside the picture" is a poster on every slide that
    has a picture, "takes the whole slide" a picture that covers it. What the deck skills read back says how each
    slide stands (``data.layouts``, slide number -> beside, full or poster); a slide that stands otherwise is
    missing, with the one call that lays it out as asked."""
    from . import deck_wishes

    wish = deck_wishes.layout([also, *(lines or [request])])  # the job's own text first: what the user said later wins
    if not wish:
        return
    layouts: dict[str, str] = {}
    name, refused = "", {}
    for s in steps:
        if s.name not in DECKS:
            continue
        if isinstance(s.data.get("not_poster"), dict):  # also from a call that changed nothing for that reason
            refused.update({str(k): v for k, v in s.data["not_poster"].items()})
            name = str(s.data.get("presentation") or name)
        if not (s.ok or s.there):
            continue
        if s.name == "office.ppt_new":
            layouts, refused = {}, {str(k): v for k, v in (s.data.get("not_poster") or {}).items()}
        got = s.data.get("layouts")
        if isinstance(got, dict):
            layouts.update({str(k): str(v) for k, v in got.items()})
            name = str(s.data.get("presentation") or name)
    if wish == "poster":
        for n in refused:
            if layouts.get(n) != "poster":
                layouts.setdefault(n, "")
    unlike = sorted(int(n) for n, layout in layouts.items() if layout != wish and n.isdigit())
    if not unlike:
        out.matched = out.matched or bool(layouts) and not out.missing
        return
    which = ", ".join(map(str, unlike))
    out.missing.append(f"the picture{'s' if len(unlike) != 1 else ''} on slide{'s' if len(unlike) != 1 else ''} "
                       f"{which} {_LAYOUT_SAID[wish]}")
    out.short.append(f"deck pictures {len(unlike)}")
    out.matched = False
    if not any(str(n) in refused for n in unlike):  # a slide that could not be made one: said, not tried again
        out.todo.append(("office.ppt_update", {**({"presentation": name} if name else {}), "image_layout": wish}))


def _why(step: Step) -> str:
    seen = str(step.out.get("seen") or "")
    if step.out.get("verified") is False and seen:
        return f"read back: {seen}"
    return str(step.out.get("error") or step.out.get("result") or step.out.get("summary") or "it did not work")
