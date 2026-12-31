"""Whole-job skills: the three commonest chains of single skills, each done in one call (speed audit D1).

* ``files.find_and_read``: find the file the user means, open it in front of them and return its text;
* ``office.excel_to_word``: from a workbook, add or change a chart, read the data and put the model's summary
  into a new Word document (saved where the user wants, when asked);
* ``web.mail_with_files``: find the files and draft one email with them attached (Gmail, Outlook on the web
  or Outlook on this PC). Drafting only: nothing here sends;
* ``office.word_many``: several new Word documents in one call ("summarise each article into its own
  document"), each saved under a file name made from its title in the place the user chose (asked once for
  the whole batch) and read back. A document this conversation already made under that title is not made
  again, so a retry or "continue" makes only the missing ones. Several are written as their files, without Word
  (``docx_write``: six took 21 s through Word on 24 Dec 2026), and opened in Word only when the user asked to
  see them (``wants_shown``). One document alone is made in Word and shown there, as ``office.word_new`` makes
  one; so is one whose folder refuses a file from Voxling (controlled folder access);
* ``web.articles_to_docs``: "the top six stories on this page, each in its own tab and its own Word document", in
  one call: it lists the stories with ``web.links`` (never a guessed address), opens them with ``web.open``, reads
  them with ``web.read``, has the user's text model summarise each (``skills.summarize``), makes the documents with
  ``office.word_many`` and checks that as many exist as were asked for. Without a text model (or with ``only_read``)
  it stops after reading and the live model writes the summaries into a second call (``documents``). When it must
  first ask where to save, it asks at once and meanwhile finds, reads and summarises (``_prepare``: at most
  ``PREPARE_S``, nothing the user can see changes, no step that needs their yes, and not when a tab is named,
  which is read by selecting it); the call after the answer opens the tabs and writes the files. That work
  belongs to the question: the runner holds its task (``SkillRunner.meanwhile``) and ends it when the user stops,
  the conversation ends or they ask for something else. When its time runs out, what is complete is kept.

``office.excel_to_word`` and ``web.mail_with_files`` take ``summary: true`` the same way: the skill reads the data or
the attached files and the text model writes the summary into the document or the email body. Live used to write
these summaries into a second tool call, and stalled right there (21 Dec 2026). A summary written here is kept with
the document it went into, when that document was written now (``summarize.keep``), so the email step for those
documents reads nothing back and asks no model again (24 Dec 2026: that cost 18.8 s).

Each model round trip costs about a second of thinking and a fair chance the model stops before the job is
done; a chain saves two to four of them.

A chain copies no work and adds no permission: every step is a call of the single skill through the same skill
runner (``runner.STEP``), with the same mode and the same way to ask the user. So each step keeps its own
argument check, risk and question, the user's limits (Settings > Apps, the one shared window), the save-place
question, the email draft guards, its read-back and its own line in the job's receipt. The chain's own risk is
"safe" and it is ``read_only`` for the receipt: its steps already put their changes there.

What a chain returns:

* ``verified`` true only when every step that changed something read the change back (``seen`` says what each
  saw); a change that was not read back leaves it unconfirmed, as for a single skill;
* a step that failed, was refused or was declined stops the chain: ``ok`` false, ``data.failed_step`` (the
  skill), ``data.status`` (its status), ``data.done`` (the skills that worked) and ``data.step_data`` (the
  failed step's own facts), and a summary saying what was done, so the model carries on with the single skills;
* several files match (or the search stopped early): nothing is opened or drafted, ``data.needs_choice`` and
  ``data.choose`` list them, and the model asks the user, then calls again with the path.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import weakref
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

from ..core import save_place
from ..core.text import N_, fmt
from . import mail_subject, summarize
from .base import SAFE, AmbiguousFileName, FunctionSkill, SkillContext, SkillResult, register

log = logging.getLogger("voxling.skills.chains")

FIND_READ = "files.find_and_read"
EXCEL_WORD = "office.excel_to_word"
MAIL_FILES = "web.mail_with_files"
WORD_MANY = "office.word_many"
ARTICLES_DOCS = "web.articles_to_docs"

FIND_LIMIT = 10  # matches asked of files.find: enough to list for the user, few enough to say aloud

# What the user calls a file -> the extensions files.find looks for.
TYPES: dict[str, tuple[str, ...]] = {
    "word": ("docx", "doc", "docm", "dotx", "rtf", "odt"),
    "excel": ("xlsx", "xlsm", "xls", "xlsb", "ods", "csv"),
    "powerpoint": ("pptx", "ppt", "pptm", "ppsx", "pps", "ppsm", "odp"),
    "pdf": ("pdf",),
    "text": ("txt", "md", "csv", "json", "log", "xml", "html", "htm", "ini", "yaml", "yml"),
}
# How each kind of file is read, by its extension.
_WORD = frozenset({"docx", "docm", "dotx", "dotm", "doc", "dot", "rtf", "odt"})
_EXCEL = frozenset({"xlsx", "xlsm", "xls", "xlsb", "ods", "xltx"})
_POWERPOINT = frozenset({"pptx", "pptm", "ppsx", "ppsm", "potx", "potm", "ppt", "pps", "pot", "odp"})
_TEXT = frozenset({"txt", "md", "markdown", "csv", "tsv", "json", "log", "xml", "html", "htm", "ini", "cfg",
                   "yaml", "yml", "toml", "py", "js", "ts", "css", "sql", "bat", "ps1", "sh", "c", "cpp", "h",
                   "cs", "java", "go", "rs", "php", "rb"})

NOT_FOUND = N_("Voxling could not find a file like that.")  # tr: why a step did not work
NOTHING_TO_FIND = N_("Say the file's name, its type or where it is.")  # tr: why a step did not work
CANNOT_READ = N_("Voxling cannot read the text of this kind of file.")  # tr: why a step did not work
NO_WORKBOOK = N_("No workbook is open in Excel. Say which file to use.")  # tr: why a step did not work
WHICH_WORKBOOK = N_("Several workbooks are open in Excel. Say which one to use.")  # tr: why a step did not work
NO_FILES = N_("Say which files to attach.")  # tr: why a step did not work
STOPPED = N_("Voxling stopped part-way through this job.")  # tr: why a job of several steps did not finish
AMBIGUOUS_NAME = N_("More than one file has that name. Give its full path.")  # tr: why a step did not work
NO_RUNNER = N_("That did not work because of a problem inside Voxling.")  # tr: why a step did not work
NO_DOCUMENTS = N_("Say what each document should hold.")  # tr: why a step did not work


# --------------------------------------------------------------------------- running the steps


class _Steps:
    """The steps of one chain call, run through the skill runner, and what they did."""

    def __init__(self, chain: str) -> None:
        from .runner import STEP

        self.chain = chain
        self.call = STEP.get()
        self.done: list[list[str]] = []  # [skill, what it did]
        self.changes: list[tuple[str, bool]] = []  # (skill, read back) for each step that changed something
        self.seen: list[str] = []

    async def do(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.call is None:  # only ever called through a runner; never run a step without its checks
            return {"ok": False, "status": "failed", "summary": "Not done: this needs Voxling's skill runner.",
                    "error": NO_RUNNER}
        out = await self.call(name, args)
        if _worked(out):
            self.done.append([name, _sentence(out.get("summary"))])
            data = out.get("data") if isinstance(out.get("data"), dict) else {}
            from ..brain.evidence import skill_changes

            if skill_changes(name) and out.get("read_only") is not True:
                self.changes.append((name, out.get("verified") is True and "unconfirmed" not in data))
            if out.get("seen"):
                self.seen.append(str(out["seen"]))
        return out

    def checked(self, name: str, ok: bool, seen: str = "") -> None:
        """A change a step made inside another step (ppt_read's open), and whether it was seen."""
        self.changes.append((name, ok))
        if ok and seen:
            self.seen.append(seen)

    def said(self, text: str) -> None:
        """Replace what the last step did with plainer words ("found ..." instead of a count)."""
        if self.done:
            self.done[-1][1] = text

    @property
    def names(self) -> list[str]:
        return [name for name, _what in self.done]

    def _before(self) -> str:
        if not self.done:
            return " Nothing was done before it."
        return " Already done: " + "; ".join(f"{name}: {what}" for name, what in self.done) + "."

    def stopped(self, name: str, out: dict[str, Any], *, why: str = "", error: Any = None) -> SkillResult:
        """The chain ends at the step ``name``: say which, why, and what was done before it."""
        status = str(out.get("status") or "failed")
        data_in = out.get("data") if isinstance(out.get("data"), dict) else {}
        reason = why or _sentence(out.get("summary")) or "it did not work."
        if status == "declined":
            reason = f"the user did not allow it ({reason}). Do not try it another way unless the user asks."
        data: dict[str, Any] = {"failed_step": name, "status": status, "done": self.names}
        if data_in:
            data["step_data"] = data_in
            # "where should I save it?", "please do the check in the open tab": ask, then call the chain again
            for key in ("needs_place", "question", "ask_user", "wall"):
                if key in data_in:
                    data[key] = data_in[key]
        summary = f"Stopped at {name}: {reason}{self._before()}"
        if data_in.get("needs_place") or data_in.get("wall"):
            summary += f" After the user answers, call {self.chain} again with the same arguments."
        elif self.done:
            summary += " Carry on from there with the single skills; do not redo the steps that worked."
        else:
            summary += " Carry on with the single skills if another way fits."
        log.info("%s stopped at %s (%s) after %d steps", self.chain, name, status, len(self.done))
        return SkillResult(False, summary, data, error=error or out.get("error") or STOPPED)

    def finish(self, summary: str, data: dict[str, Any]) -> SkillResult:
        """Every step worked: verified only when every change was read back. ``data.paths`` always lists the files
        the job made or read (from ``path`` and ``documents``), so the live side's task record finds them."""
        data = {**data, "done": self.names}
        if "paths" not in data:
            found = [str(data["path"])] if data.get("path") else []
            found += [str(d["path"]) for d in data.get("documents") or [] if isinstance(d, dict) and d.get("path")]
            data["paths"] = list(dict.fromkeys(found))
        verified: bool | None = None
        if self.changes:
            unread = [name for name, ok in self.changes if not ok]
            if unread:
                from .runner import UNCONFIRMED_HINT

                data["unconfirmed"] = f"Not read back: {', '.join(unread)}. {UNCONFIRMED_HINT}"
            else:
                verified = True
        return SkillResult(True, summary, data, verified=verified, seen="; ".join(self.seen)[:600])


def _worked(out: dict[str, Any]) -> bool:
    return bool(out.get("ok")) and out.get("status", "done") == "done"


def _sentence(text: Any) -> str:
    return " ".join(str(text or "").split())[:400]


def _data(out: dict[str, Any]) -> dict[str, Any]:
    data = out.get("data")
    return data if isinstance(data, dict) else {}


# --------------------------------------------------------------------------- finding a file


def _pattern(name: str) -> str:
    """files.find's name pattern for the words the user said: "budget report" also finds Budget_Report.xlsx."""
    text = " ".join(str(name or "").replace("[", " ").replace("]", " ").strip("\"' ").split())
    if not text:
        return ""
    if any(c in text for c in "*?"):
        return text
    words = [w for w in re.split(r"[\s_\-.]+", text) if w]
    if len(words) <= 1:
        return words[0] if words else ""
    return "*" + "*".join(words) + "*"


def _find_args(spec: dict[str, Any]) -> dict[str, Any] | None:
    """The files.find call for what the user said about a file; None when nothing was said to look for."""
    pattern = _pattern(str(spec.get("name") or ""))
    exts = TYPES.get(str(spec.get("type") or "").strip().lower(), ())
    if not pattern and not exts:
        return None
    args: dict[str, Any] = {"kind": "file", "limit": FIND_LIMIT}
    folder = " ".join(str(spec.get("folder") or "").split())
    if folder.casefold() in ("current folder", "current_folder", "this folder", "here", "the open folder"):
        args["scope"] = "current_folder"
    elif folder:
        args["folder"] = folder
    if pattern:
        args["name"] = pattern
    if exts:
        args["extensions"] = list(exts)
    return args


def _what(spec: dict[str, Any]) -> str:
    """The file the user described, in words for the model ("budget (excel) in Downloads")."""
    name = str(spec.get("name") or "").strip()
    kind = str(spec.get("type") or "").strip()
    what = f'"{name}"' if name else f"a {kind} file" if kind else "the file"
    if name and kind:
        what += f" ({kind})"
    folder = str(spec.get("folder") or "").strip()
    return what + (f" in {folder}" if folder else "")


async def _locate(steps: _Steps, spec: dict[str, Any], again: str,
                  open_ok: bool = False) -> tuple[str, SkillResult | None]:
    """``(path, None)`` for the one file that matches, or ``("", result)`` to return: not found, several to
    choose from, or a failed search. ``again``: how to call again once the user has chosen. ``open_ok``: a
    document Voxling made in this conversation and never saved may be the answer, by its name (an attachment:
    the mail skills save it first)."""
    args = _find_args(spec)
    if args is None:
        return "", SkillResult(False, "Not done: give the file's name, its type or a path.", {"done": steps.names},
                               error=NOTHING_TO_FIND)
    out = await steps.do("files.find", args)
    if not _worked(out):
        return "", steps.stopped("files.find", out)
    data = _data(out)
    matches = [m for m in data.get("matches") or [] if isinstance(m, dict) and m.get("path")
               and m.get("kind", "file") == "file"]
    if not matches and data.get("source") == "made":
        unsaved = [u for u in data.get("open_unsaved") or [] if isinstance(u, dict) and u.get("name")]
        if open_ok and len(unsaved) == 1:
            steps.said(f"found {unsaved[0]['name']}, open in {unsaved[0].get('app') or 'Office'} and never saved")
            return str(unsaved[0]["name"]), None
        out = await steps.do("files.find", args)  # the same call again searches the disk
        if not _worked(out):
            return "", steps.stopped("files.find", out)
        data = _data(out)
        matches = [m for m in data.get("matches") or [] if isinstance(m, dict) and m.get("path")
                   and m.get("kind", "file") == "file"]
    complete = data.get("complete", True) is not False
    what = _what(spec)
    if not matches:
        early = "" if complete else " (the search stopped before it finished)"
        steps.done.pop()  # a search that found nothing did nothing to carry on from
        return "", steps.stopped("files.find", {"status": "failed", "data": data}, error=NOT_FOUND,
                                 why=f"no file matched {what}{early}. Ask the user where it is or what it is "
                                     "called; nothing was opened.")
    if len(matches) > 1 or not complete:
        listed = [{"path": m["path"], "modified": m.get("modified", "")} for m in matches[:FIND_LIMIT]]
        names = "; ".join(PureWindowsPath(m["path"]).name for m in listed)
        if len(matches) > 1:
            head = f"{len(matches)}{'+' if len(matches) >= FIND_LIMIT else ''} files match {what}: {names}."
        else:
            head = f"The search stopped before it finished, so {names} may not be the only file that matches {what}."
        summary = (f"Nothing done yet. {head} Ask the user which one they mean (say the file names and folders, "
                   f"not whole paths), then {again}.")
        return "", SkillResult(True, summary, {"needs_choice": True, "choose": listed, "complete": complete,
                                               "done": steps.names})
    path = str(matches[0]["path"])
    steps.said(f"found {path}")
    return path, None


def _choice_or_failure(result: SkillResult | None) -> SkillResult:
    """The result ``_locate`` gave instead of a path."""
    if result is None:
        return SkillResult(False, "Not done: no file was found.", {}, error=NOT_FOUND)
    return result


# --------------------------------------------------------------------------- files.find_and_read


def _ext(path: str) -> str:
    return PureWindowsPath(path).suffix.lower().lstrip(".")


async def _find_and_read(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    steps = _Steps(FIND_READ)
    want_open = args.get("open", True) is not False
    path = " ".join(str(args.get("path") or "").split())
    if not path:
        path, held = await _locate(steps, args, f"call {FIND_READ} again with that file's path")
        if not path:
            return _choice_or_failure(held)
    elif not _ext(path):  # a bare name without its extension: find it the way the reading skills would
        try:
            path = str(await asyncio.to_thread(ctx.find_existing, path))
        except AmbiguousFileName:
            return steps.stopped(FIND_READ, {"status": "failed"}, error=AMBIGUOUS_NAME,
                                 why=f'more than one file is called "{path}". Call again with its full path, or with '
                                     "name and type to list them.")
        except (ValueError, OSError):
            pass  # the steps say what is wrong with it
    ext = _ext(path)
    data: dict[str, Any] = {"path": path, "opened": False}
    said: list[str] = []
    if ext in _POWERPOINT:
        out = await steps.do("office.ppt_read", {"path": path, "show": want_open})
        if not _worked(out):
            return steps.stopped("office.ppt_read", out)
        found = _data(out)
        if want_open:  # the runner opened it (files.open) before reading, as for a single ppt_read
            data["opened"] = True
            steps.checked("files.open", found.get("foreground") is True,
                          f'the presentation "{PureWindowsPath(path).name}" is in front')
        data.update({k: v for k, v in found.items() if k not in ("path", "foreground")})
        said.append(_sentence(out.get("summary")))
    elif ext in _WORD:
        if want_open:
            out = await steps.do("office.word_open", {"path": path})
            if not _worked(out):
                return steps.stopped("office.word_open", out)
            data["opened"] = True
            said.append(_sentence(out.get("summary")))
        out = await steps.do("office.word_read", {"path": path})
        if not _worked(out):
            return steps.stopped("office.word_read", out)
        data.update({k: v for k, v in _data(out).items() if k != "path"})
        said.append(_sentence(out.get("summary")))
    elif ext in _EXCEL:
        # Excel's cells are read from the open workbook, so the file opens in Excel even when not asked.
        out = await steps.do("office.excel_open", {"path": path})
        if not _worked(out):
            return steps.stopped("office.excel_open", out)
        data["opened"] = True
        book = str(_data(out).get("workbook") or PureWindowsPath(path).name)
        said.append(_sentence(out.get("summary")))
        out = await steps.do("office.excel_read", {"workbook": book})
        if not _worked(out):
            return steps.stopped("office.excel_read", out)
        data.update({k: v for k, v in _data(out).items() if k != "path"})
        said.append(_sentence(out.get("summary")))
    else:
        readable = ext in _TEXT
        if not readable and not want_open:
            return steps.stopped(FIND_READ, {"status": "failed"}, error=CANNOT_READ,
                                 why=f"Voxling has no reader for .{ext or '?'} files. Open it (open true) and read "
                                     "what the user needs on the screen with look.")
        if want_open:
            out = await steps.do("files.open", {"path": path})
            if not _worked(out):
                return steps.stopped("files.open", out)
            data["opened"] = True
            said.append(_sentence(out.get("summary")))
        if readable:
            out = await steps.do("files.read", {"path": path})
            if not _worked(out):
                return steps.stopped("files.read", out)
            data.update({k: v for k, v in _data(out).items() if k != "path"})
            said.append(_sentence(out.get("summary")))
        else:
            data["text_read"] = False
            said.append(f"Voxling cannot read the text of a .{ext or '?'} file itself: it is open on the screen, so "
                        "read what the user needs there with look.")
    return steps.finish(" ".join(s for s in said if s) or f"Read {path}.", data)


def _describe_find_read(a: dict[str, Any]) -> str:
    what = str(a.get("path") or "").strip() or _what(a)
    return f"Find {what}, open it and read it." if a.get("open", True) is not False else f"Find {what} and read it."


# --------------------------------------------------------------------------- office.excel_to_word


_CHARTED: dict[int, tuple[Any, set[str]]] = {}  # id(the request's SaveJob) -> (a weak reference to it, charts made)


def _chart_made(key: str, *, remember: bool = False) -> bool:
    """Was this chart already made in this request (the first call made it; the second call writes the summary)?"""
    job = save_place.JOB.get()
    if job is None:
        return False
    held = _CHARTED.get(id(job))
    if held is None or held[0]() is not job:
        if not remember:
            return False
        for stale in [k for k, (ref, _s) in _CHARTED.items() if ref() is None]:
            del _CHARTED[stale]
        held = (weakref.ref(job), set())
        _CHARTED[id(job)] = held
    if remember:
        held[1].add(key)
        return True
    return key in held[1]


def _book_name(value: str) -> str:
    return PureWindowsPath(value.strip().strip("\"'")).name.casefold()


def _open_book(books: list[dict[str, Any]], wanted: str) -> str:
    """The open workbook ``wanted`` names (its name, with or without extension, or a file path), or ""."""
    name = _book_name(wanted)
    stem = PureWindowsPath(name).stem if PureWindowsPath(name).suffix else name
    for book in books:
        have = str(book.get("name") or "")
        low = have.casefold()
        if low == name or PureWindowsPath(low).stem == stem:
            return have
    return ""


def _path_like(value: str) -> bool:
    return any(c in value for c in "\\/:") or value.startswith("~")


async def _excel_to_word(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    steps = _Steps(EXCEL_WORD)
    wanted = " ".join(str(args.get("workbook") or "").split())
    sheet = str(args.get("sheet") or "").strip()
    rng = str(args.get("range") or "").strip()
    out = await steps.do("office.excel_list", {})
    if not _worked(out):
        return steps.stopped("office.excel_list", out)
    books = [b for b in _data(out).get("workbooks") or [] if isinstance(b, dict) and b.get("name")]
    book = _open_book(books, wanted) if wanted else ""
    if wanted and not book:
        path = wanted
        if not _path_like(wanted):
            path, held = await _locate(steps, {"name": wanted, "type": "excel"},
                                       f"call {EXCEL_WORD} again with that file's path as workbook")
            if not path:
                return _choice_or_failure(held)
        out = await steps.do("office.excel_open", {"path": path})
        if not _worked(out):
            return steps.stopped("office.excel_open", out)
        book = str(_data(out).get("workbook") or PureWindowsPath(path).name)
    elif not wanted:
        active = [b for b in books if b.get("active")] or (books if len(books) == 1 else [])
        if not active:
            return steps.stopped("office.excel_list", {"status": "failed"},
                                 error=NO_WORKBOOK if not books else WHICH_WORKBOOK,
                                 why=("no workbook is open in Excel. Ask the user which file, then call "
                                      f"{EXCEL_WORD} again with workbook." if not books else
                                      "several workbooks are open and none is in front. Ask the user which one, "
                                      f"then call {EXCEL_WORD} again with workbook."))
        book = str(active[0]["name"])
    target: dict[str, Any] = {"workbook": book}
    if sheet:
        target["sheet"] = sheet

    out = await steps.do("office.excel_read", {**target, **({"range": rng} if rng else {})})
    if not _worked(out):
        return steps.stopped("office.excel_read", out)
    table = _data(out)
    data: dict[str, Any] = {"workbook": table.get("workbook") or book, "sheet": table.get("sheet") or sheet,
                            "range": table.get("range", "")}
    if not table.get("values"):
        return steps.stopped("office.excel_read", {"status": "failed", "data": table},
                             why=f"{_sentence(out.get('summary'))} There is no data to chart or summarise.")
    said = [_sentence(out.get("summary"))]

    for key, skill in (("chart", "office.excel_chart"), ("chart_update", "office.excel_chart_update")):
        spec = args.get(key)
        if not isinstance(spec, dict):
            continue
        step_args = {**spec, **target}
        if key == "chart" and rng:
            step_args.setdefault("range", rng)
        fingerprint = json.dumps([skill, step_args], sort_keys=True, default=str)
        if key == "chart" and _chart_made(fingerprint):
            said.append("The chart was already made earlier in this request, so no second one was added.")
            continue
        out = await steps.do(skill, step_args)
        if not _worked(out):
            return steps.stopped(skill, out)
        if key == "chart":
            _chart_made(fingerprint, remember=True)
        data["chart"] = _data(out).get("chart") or _data(out).get("name") or ""
        said.append(_sentence(out.get("summary")))

    summary = {k: args[k] for k in ("title", "paragraphs", "text") if args.get(k)}
    written: summarize.Summary | None = None
    if not summary and args.get("summary") is True:  # the user's text model writes it, from the data just read
        from . import xlsx_text

        charts = [str(data["chart"])] if data.get("chart") else []
        text = xlsx_text.values_text(table.get("values") or [], sheet=str(data.get("sheet") or ""), charts=charts)
        if table.get("truncated"):
            text += "\n[the sheet has more cells than shown]"
        try:
            made = await summarize.summarize([(str(data.get("workbook") or ""), text, "sheet")], ctx,
                                             language=str(args.get("language") or ""))
        except summarize.Unavailable as exc:
            log.info("%s: no summary (%s); the live model writes it", EXCEL_WORD, exc)
            made = []
        if made and made[0] is not None:
            summary = {"title": made[0].title, "paragraphs": made[0].paragraphs}
            written = made[0]
            steps.done.append(["summaries", "wrote the summary of the data"])
    if not summary:
        data.update(values=table.get("values"), truncated=table.get("truncated", False))
        if table.get("total_range"):
            data["total_range"] = table["total_range"]
        said.append(f"Nothing is in Word yet: write the summary from data.values, then call {EXCEL_WORD} again with "
                    "the same workbook, title and paragraphs (leave chart and chart_update out: they are done).")
        return steps.finish(" ".join(said), data)

    out = await steps.do("office.word_new", summary)
    if not _worked(out):
        return steps.stopped("office.word_new", out)
    document = str(_data(out).get("document") or "")
    data["document"] = document
    said.append(_sentence(out.get("summary")))
    path = str(args.get("path") or "").strip()
    if path:
        out = await steps.do("office.word_save", {"document": document, "path": path})
        if not _worked(out):
            return steps.stopped("office.word_save", out)
        saved = _data(out)
        data["path"] = str(saved.get("path") or path)
        if saved.get("document"):
            data["document"] = saved["document"]
        said.append(f"Saved the document to {data['path']}.")
        if written is not None:  # "email it with a short summary" later: no second reading, no second model call
            summarize.keep(ctx.opened_tabs, str(data.get("workbook") or ""), written,
                           summarize.language_name(str(args.get("language") or ""), ctx.settings), file=data["path"],
                           stamp=await asyncio.to_thread(summarize.stamp_of, data["path"]))
    return steps.finish(" ".join(s for s in said if s), data)


def _describe_excel_word(a: dict[str, Any]) -> str:
    book = str(a.get("workbook") or "").strip() or "the open workbook"
    text = f"Read {book}"
    if isinstance(a.get("chart"), dict):
        text += ", add a chart"
    elif isinstance(a.get("chart_update"), dict):
        text += ", change its chart"
    if a.get("title") or a.get("paragraphs") or a.get("text"):
        text += " and put the summary in a new Word document"
        if a.get("path"):
            text += f" saved as {a['path']}"
    return text + "."


def _normalize_excel_word(args: dict[str, Any]) -> dict[str, Any]:
    """The summary in the shapes office.word_new takes (paragraphs as plain strings, bullets, content -> text)."""
    from .office import _normalize_word_text

    return _normalize_word_text(args, has_title=True, has_path=True)


# --------------------------------------------------------------------------- web.mail_with_files


async def _mail_with_files(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    steps = _Steps(MAIL_FILES)
    files = [str(f).strip() for f in args.get("attachments") or [] if str(f).strip()]
    wanted = [w for w in args.get("find") or [] if isinstance(w, dict)]
    if not files and not wanted:
        return SkillResult(False, "Not done: give the files to attach in find or attachments. For an email without "
                           "files use web.mail_draft (Gmail, Outlook on the web) or office.outlook_draft.",
                           {"done": []}, error=NO_FILES)
    for spec in wanted:
        path, held = await _locate(steps, spec, f"call {MAIL_FILES} again with that file's path in attachments "
                                                "(instead of its find entry)", open_ok=True)
        if not path:
            return _choice_or_failure(held)
        if path not in files:
            files.append(path)
    if args.get("save"):
        # "Save it and attach it to an email": each attached document that is open in Word, Excel or PowerPoint is
        # saved first, in place (no question: it is the document's own file), then attached from that file.
        from .office import open_saved_document

        for i, file in enumerate(list(files)):
            hit = await open_saved_document(file)
            if hit is None:
                continue
            skill, key, name, full = hit
            out = await steps.do(skill, {key: name})
            if not _worked(out):
                return steps.stopped(skill, out)
            files[i] = str(_data(out).get("path") or full)
    said: list[str] = []
    held = await _save_unsaved(steps, files, ctx, said)  # before the summary: a question comes at once, and nothing is lost
    if held is not None:
        return held
    mail: dict[str, Any] = {k: args[k] for k in ("to", "cc", "bcc", "subject", "body") if args.get(k)}
    if args.get("summary") is True:
        body, held = await _summary_body(steps, files, ctx, str(args.get("language") or ""),
                                         str(args.get("body") or ""))
        if held is not None:
            return held
        mail["body"] = body
    mail["attachments"] = files
    service = str(args.get("service") or "gmail")
    if service == "outlook" and not args.get("on_the_web"):
        skill = "office.outlook_draft"
    else:
        skill = "web.mail_draft"
        mail = {"service": service, **({"on_the_web": True} if args.get("on_the_web") else {}), **mail}
    out = await steps.do(skill, mail)
    if not _worked(out):
        return steps.stopped(skill, out)
    if isinstance(ctx.opened_tabs, dict):
        ctx.opened_tabs.pop(MAIL_SUMMARIES, None)  # they are in the email: a new one gets new words
    data = {k: v for k, v in _data(out).items() if k != "attachments"}
    data["attachments"] = files
    summary = _sentence(out.get("summary"))
    if "not sent" not in summary.casefold():
        summary += " Not sent: the draft stays for the user."
    return steps.finish(" ".join([*said, summary]), data)


# In the conversation's memory (``SkillContext.opened_tabs``):
SAVED_FIRST = ("mail.saved_first",)  # an open document's name before it was saved -> the file it was saved to
MAIL_SUMMARIES = ("mail.summaries",)  # the summaries written for an email that is not drafted yet, by file


async def _save_unsaved(steps: _Steps, files: list[str], ctx: SkillContext, said: list[str]) -> SkillResult | None:
    """Each of ``files`` that names a document open in Office and never saved is saved, and replaced by its file,
    once that is on disk and can be read. None when all are files now; else the result to return: the question where
    to save (asked only when neither the request nor the conversation before it says so), or why the save failed.
    ``said`` gets a sentence for each file saved.

    25 Dec 2026: this was left to the draft's own step. The question came after the summary had been written (15 s),
    as a failed job, and the answer had the summary written a second time."""
    from pathlib import Path

    from . import office

    memory = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else {}
    for i, file in enumerate(list(files)):
        hit = await office.unsaved_attachment(file, ctx)
        if hit is None:
            # The same call again, after the save worked and a later step did not: the name is a file by now.
            # Only a bare name: a file given with its folder is that file.
            bare = PureWindowsPath(file).name == file
            now = (memory.get(SAVED_FIRST) or {}).get(_open_name(file)) if bare else None
            if now and await asyncio.to_thread(Path(now).is_file):
                files[i] = now
            continue
        skill, key, name, file_name = hit
        log.info("%s: an attachment is an open document that was never saved; saving it first (%s)", MAIL_FILES, skill)
        await asyncio.to_thread(save_place.as_earlier, memory, ctx.settings)
        out = await steps.do(skill, {key: name, "path": file_name})
        if not _worked(out):
            return steps.stopped(skill, out)
        path = str(_data(out).get("path") or "")
        if not path or await office.wait_for_file(path) == "missing":
            return steps.stopped(skill, {"status": "failed"}, why=f"{name} was saved, but its file is not on disk")
        memory.setdefault(SAVED_FIRST, {})[_open_name(name)] = path
        said.append(f"{name} had never been saved, so Voxling saved it to {path} first.")
        files[i] = path
    return None


def _open_name(file: str) -> str:
    """"Book1" for "Book1" and "Book1.xlsx": the name of a document that is open and has no file."""
    name = PureWindowsPath(str(file)).name.casefold()
    stem, dot, ext = name.rpartition(".")
    return stem if dot and ext in _WORD | _EXCEL | _POWERPOINT else name


def _normalize_mail(args: dict[str, Any]) -> dict[str, Any]:
    """The shapes Gemini Live sends (probe, 21 Dec 2026): find as a file name or a list of names, the service as
    "Gmail", one address as a string, "summarise" for summary."""
    find = args.get("find")
    if isinstance(find, (str, dict)):
        find = [find]
    if isinstance(find, list):
        args["find"] = [{"name": f.strip()} if isinstance(f, str) else f for f in find
                        if (isinstance(f, str) and f.strip()) or isinstance(f, dict)]
    if isinstance(args.get("service"), str):
        args["service"] = args["service"].strip().lower().removesuffix(".com").replace("google mail", "gmail")
    for key in ("to", "cc", "bcc"):
        if isinstance(args.get(key), str):
            # Addresses may come with spaces between them; names ("Sara Ahmed, Omar") only with commas.
            every = all("@" in a for a in args[key].split())
            args[key] = [a.strip() for a in re.split(r"[,;\s]+" if every else r"[,;،؛]+", args[key]) if a.strip()]
    for key in ("summarise", "summarize"):
        if key in args and "summary" not in args:
            args["summary"] = args.pop(key)
    return args


FILE_TEXT_CHARS = 12_000  # of each file, for its summary


def _block_text(blocks: list[Any]) -> str:
    lines = []
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        if isinstance(b.get("table"), list):
            lines += [" | ".join(str(c) for c in row) for row in b["table"] if isinstance(row, list)]
        elif b.get("text"):
            lines.append(str(b["text"]))
    return "\n".join(lines)


def _slide_text(slides: list[Any]) -> str:
    parts = []
    for s in slides or []:
        if isinstance(s, dict):
            part = [f"Slide {s.get('number')}: {s.get('title') or ''}".rstrip(": "), str(s.get("text") or "")]
            if s.get("notes"):
                part.append(f"Notes: {s['notes']}")
            parts.append("\n".join(p for p in part if p))
    return "\n\n".join(parts)


async def _file_text(steps: _Steps, file: str, ctx: SkillContext) -> tuple[str, str, str]:
    """``(text, kind for the summary, why not)`` of a file about to be attached, read the way the reading skills
    read it: Excel from the saved file (its cells and its charts' titles), Word and PowerPoint with their read
    skills, text files with files.read. A document open in Office and never saved is read from the app."""
    from pathlib import Path

    from . import xlsx_text

    ext = _ext(file)
    on_disk = bool(ext) and PureWindowsPath(file).parent.name != ""
    if not on_disk:  # a name: the document open in Office first (what the draft attaches), else that file on disk
        why = ""
        readers = [("office.excel_read", {"workbook": file}), ("office.ppt_read", {"presentation": file}),
                   ("office.word_read", {"document": file})]
        first = 0 if ext in _EXCEL else 1 if ext in _POWERPOINT else 2
        for skill, call in [readers[first], *(r for i, r in enumerate(readers) if i != first)]:
            if ext and ((skill == "office.excel_read") != (ext in _EXCEL) or (skill == "office.ppt_read") !=
                        (ext in _POWERPOINT) or (skill == "office.word_read") != (ext in _WORD)):
                continue  # "Sales.xlsx" is never a Word document
            text, kind, why = await _read_with(steps, skill, call)
            if text.strip():
                return text, kind, ""
        try:
            path = await asyncio.to_thread(ctx.find_existing, file)
            if not Path(path).is_file():
                return "", "file", why or "it is not open and no file has that name"
        except Exception:  # noqa: BLE001 - several files have that name, or a bad name
            return "", "file", why or "it is not open and no single file has that name"
        file, on_disk = str(path), True
    if ext in ("xlsx", "xlsm") and on_disk:
        try:
            path = await asyncio.to_thread(ctx.find_existing, file)
            from .base import check_path

            check_path(Path(path), allow_share=ctx.home is None)
            book = await asyncio.to_thread(xlsx_text.read, Path(path))
        except Exception as exc:  # noqa: BLE001 - damaged, protected with a password, not there
            return "", "sheet", _sentence(getattr(exc, "message", "") or str(exc)) or type(exc).__name__
        steps.done.append(["read", f"read {PureWindowsPath(file).name}: {len(book['sheets'])} sheets"])
        return book["text"], "sheet", "" if book["text"].strip() else "the workbook is empty"
    if ext in _WORD:
        reader = ("office.word_read", {"path": file})
    elif ext in _POWERPOINT:
        reader = ("office.ppt_read", {"path": file})
    elif ext in _TEXT:
        reader = ("files.read", {"path": file})
    else:
        return "", "file", f"Voxling has no reader for .{ext or '?'} files"
    return await _read_with(steps, *reader)


async def _read_with(steps: _Steps, skill: str, call: dict[str, Any]) -> tuple[str, str, str]:
    """``(text, kind, why not)`` from one reading skill's result."""
    from . import xlsx_text

    out = await steps.do(skill, call)
    if not _worked(out):
        return "", "file", _sentence(out.get("summary")) or "it could not be read"
    data = _data(out)
    if skill == "office.word_read":
        text, kind = _block_text(data.get("blocks") or []), "file"
    elif skill == "office.ppt_read":
        text, kind = _slide_text(data.get("slides") or []), "file"
    elif skill == "office.excel_read":
        text, kind = xlsx_text.values_text(data.get("values") or [], sheet=str(data.get("sheet") or "")), "sheet"
    else:
        text, kind = str(data.get("text") or ""), "file"
    return text, kind, "" if text.strip() else "it has no text"


async def _summary_body(steps: _Steps, files: list[str], ctx: SkillContext, language: str,
                        body: str) -> tuple[str, SkillResult | None]:
    """The email body with a summary of each attached file (after the user's own words, if any), or
    ``("", result)``: the result to return instead (no text model: the files' text goes back to the live model,
    which writes the body and calls again).

    A file this conversation wrote a summary into (``summarize.kept``: the documents of ``web.articles_to_docs``, the
    report of ``office.excel_to_word``) is not read back and no model is asked again: the body takes that summary,
    its short form when there are several files or it is a long one. The others are read and summarised by the
    text model."""
    import time as _time

    began = _time.perf_counter()
    memory = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else None
    # What was written for this email before a later step failed: used whole, never written a second time.
    mine: dict = memory.setdefault(MAIL_SUMMARIES, {}) if memory is not None else {}
    known: list[tuple[str, summarize.Summary | None]] = []  # every file that has or gets a summary, in order
    read: list[tuple[str, str, str]] = []
    paths: list[tuple[str, Any]] = []  # of those read: the file, and its stamp from before it was read
    whole: set[int] = set()  # places in ``known`` whose summary was written for this email
    failed: list[str] = []
    for file in files:
        name = PureWindowsPath(file).name or file
        ready = await _kept_summary(mine, file, ctx, language)
        if ready is not None:
            whole.add(len(known))
            known.append((name, ready))
            continue
        ready = await _kept_summary(memory, file, ctx, language)
        if ready is not None:
            known.append((name, ready))
            continue
        stamp = await asyncio.to_thread(summarize.stamp_of, file)
        text, kind, why = await _file_text(steps, file, ctx)
        if text.strip():
            read.append((name, text[:FILE_TEXT_CHARS], kind))
            paths.append((file, stamp))
            known.append((name, None))
        else:
            failed.append(f"{name} ({why})")
    reused = sum(1 for _n, s in known if s is not None)
    if not known:
        return "", steps.stopped(MAIL_FILES, {"status": "failed"}, error=CANNOT_READ,
                                 why="Voxling could not read the files to summarise them: " + "; ".join(failed)
                                     + ". Nothing was drafted. Tell the user, or draft it without a summary.")
    made: list[summarize.Summary | None] = []
    if read:
        try:
            made = await summarize.summarize(read, ctx, language=language)
        except summarize.Unavailable as exc:
            log.info("%s: no summary (%s); the live model writes it", MAIL_FILES, exc)
    lang = summarize.language_name(language, ctx.settings)
    for (file, stamp), s in zip(paths, made):
        if s is not None and stamp is not None:
            summarize.keep(mine, "email", s, lang, file=file, stamp=stamp)
    if not reused and (not made or not any(made)):
        return "", SkillResult(True, "Nothing drafted yet: Voxling read the files (data.files) but could not write "
                               f"the summary itself. Write a short summary from data.files, then call {MAIL_FILES} "
                               "again with the same service, to and subject, attachments data.attachments (no find, "
                               "no save), your summary in body and summary false.",
                               {"files": [{"name": n, "text": t[:6000]} for n, t, _k in read], "attachments": files,
                                "not_read": failed, "done": steps.names, "next": "write the body, then call again"})
    wrote = sum(1 for s in made if s)
    if reused:
        steps.done.append(["summaries", f"used the summaries of {reused} files written earlier in this conversation"
                           + (f" and wrote {wrote} more" if wrote else "")])
    else:
        steps.done.append(["summaries", f"wrote a summary of {wrote} files"])
    parts = [body.strip()] if body.strip() else []
    several = len(known) > 1
    fresh = iter(made)
    for i, (name, ready) in enumerate(known):
        s = ready if ready is not None else next(fresh, None)
        if s is None:
            failed.append(f"{name} (the text model did not answer)")
            continue
        if ready is not None and i not in whole:
            # "a short summary": of several documents the start of each, of one all of it when it is short already;
            # the attached documents hold the rest
            s = s.short() if several else s.brief()
        parts.append((f"## {s.title}\n\n" if several or not body.strip() else "") + _summary_lines(s))
    if failed:
        log.info("%s: no summary of %d files", MAIL_FILES, len(failed))
    log.info("%s: summaries of %d files in %.1f s (%d kept from earlier in this conversation, %d read and written now)",
             MAIL_FILES, len(known), _time.perf_counter() - began, reused, wrote)
    return "\n\n".join(parts), None


async def _kept_summary(memory: dict | None, file: str, ctx: SkillContext, language: str) -> summarize.Summary | None:
    """The summary this conversation wrote into ``file`` (a path, or a name that is one file), else None."""
    if not summarize.any_kept(memory):
        return None
    path = file
    if PureWindowsPath(file).parent.name == "":  # a name: the file the attaching finds for it
        try:
            path = str(await asyncio.to_thread(ctx.find_existing, file))
        except Exception:  # noqa: BLE001 - several files have that name, or none
            return None
    if not summarize.has(memory, path):
        return None
    return summarize.kept(memory, path, language, ctx.settings, stamp=await asyncio.to_thread(summarize.stamp_of, path))


def _summary_lines(s: summarize.Summary) -> str:
    """A summary as a part of an email body (light Markdown, ``core.mail_markup``): an empty line between its
    paragraphs, its points as one list."""
    out: list[str] = []
    listed = False
    for p in s.paragraphs:
        point = p.get("style") == "List Bullet"
        if out and not (point and listed):
            out.append("")
        out.append(("- " if point else "") + str(p.get("text") or ""))
        listed = point
    return "\n".join(out)


def _describe_mail(a: dict[str, Any]) -> str:
    n = len(a.get("attachments") or []) + len(a.get("find") or [])
    where = {"gmail": "Gmail", "outlook": "Outlook on the web" if a.get("on_the_web") else "Outlook"}.get(
        str(a.get("service") or ""), "an")
    files = f"{n} file{'s' if n != 1 else ''}" if n else "files"
    first = "Save the open files, then draft" if a.get("save") else "Draft"
    return f"{first} {'an' if where == 'an' else 'a ' + where} email with {files} attached (not sent)."


# --------------------------------------------------------------------------- office.word_many


MANY_MAX = 10  # documents in one call
NAME_MAX = 80  # characters of a file name made from a title
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED = frozenset({"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))})


def safe_name(title: str, fallback: str = "Document") -> str:
    """A Windows file name (without extension) made from a document's title: no characters Windows refuses, no
    trailing dots or spaces, at most ``NAME_MAX`` characters (cut between words), never a device name."""
    text = _BAD_NAME.sub(" ", str(title or ""))
    text = " ".join(text.split()).strip(" .")
    if len(text) > NAME_MAX:
        cut = text[:NAME_MAX]
        text = (cut.rsplit(" ", 1)[0] if " " in cut[NAME_MAX // 2:] else cut).strip(" .,;-")
    if not text:
        text = fallback
    if text.split(".", 1)[0].strip().casefold() in _RESERVED:
        text = f"{text}_"
    return text


def _made_docx(made: tuple[str, ...] | list[str]) -> list[PureWindowsPath]:
    from pathlib import Path

    out = []
    for raw in made or ():
        p = PureWindowsPath(str(raw))
        if p.suffix.lower() == ".docx":
            try:
                if Path(str(p)).is_file():
                    out.append(p)
            except OSError:
                continue
    return out


def _made_before(base: str, made: list[PureWindowsPath], claimed: set[str]) -> PureWindowsPath | None:
    """The document this conversation already made for a title (its file is "<base>.docx", or "<base> (2).docx"
    when the name was taken), not yet matched to another document of this call."""
    want = base.casefold()
    for p in made:
        key = str(p).casefold()
        if key in claimed:
            continue
        stem = p.stem.casefold()
        if stem == want or re.fullmatch(re.escape(want) + r" \(\d+\)", stem):
            return p
    return None


def _doc_args(spec: dict[str, Any]) -> dict[str, Any]:
    out = {k: spec[k] for k in ("title", "paragraphs", "text") if spec.get(k)}
    return out


# "Open them", "show me the documents", in the five languages: a verb that shows, then the documents (or "them",
# once documents were spoken of). "Open the top six articles and put each in a document" opens articles, not these.
_SHOW_VERB = (r"(?:open(?:s|ed|ing)?|show(?:s|ing)?|display|bring up|let me see|pull up|view|"
              r"abre|abrir|abrelos|abrelas|abreme|muestra(?:me|los|las)?|mostrar|ensena(?:me)?|dejame ver|"
              r"ouvre(?:z)?(?:-les|-moi)?|ouvrir|montre(?:z)?(?:-moi|-les)?|affiche(?:z|r)?(?:-les)?|"
              r"toon|tonen|laat (?:ze |me )?(?:ze )?zien|bekijk|"
              r"[وف]?افتح\w*|[وف]?تفتح\w*|[وف]?اعرض\w*|ورين[يى]\w*|ورج[يى]ن[يى]\w*|فرج[يى]ن[يى]\w*|خلين[يى] اشوف\w*)")
_DOC_NOUN = (r"(?:word )?(?:documents?|docs?|docx|files?|documentos?|archivos?|ficheros?|fichiers?|documenten|"
             r"bestanden|(?:ال)?مستند\w*|(?:ال)?ملف\w*|(?:ال)?وثا[يئ]ق|(?:ال)?وثيق\w*)")
# What the verb shows, once documents were spoken of: a word that can only mean them ("them", "all of them", "each
# one"), or one that could also start a name ("those", "les") when nothing follows it ("open those links" opens links).
_THEM = (r"(?:(?:them(?: all)?|it|all of (?:them|those|these)|each (?:one|of them)|every one(?: of them)?|"
         r"both of them|ze|هم|ها)(?!\w)|(?:those|these|los|las|les)(?=\s*(?:$|[.,;!?،؛])))")
_GAP = r"[^\n]{0,200}?"  # the rest of the sentence, or the next one ("... on my desktop. Then open them.")
_AFTER = r"(?=\s*(?:$|[.,;!?،؛]|(?:when|once|after|afterwards|as soon|please|too|then)(?!\w)))"
_SHOW_THEN_DOCS = re.compile(rf"(?<!\w){_SHOW_VERB}(?!\w)(?:\s+\w+){{0,3}}?\s+(?:{_DOC_NOUN})(?!\w)")  # "open the six documents"
_DOCS_THEN_SHOWN = re.compile(
    rf"(?<!\w)(?:{_DOC_NOUN})(?!\w){_GAP}(?<!\w){_SHOW_VERB}(?!\w)\s+(?:me\s+)?{_THEM}|"  # "...documents. Then open them"
    rf"(?<!\w)(?:{_DOC_NOUN})(?!\w){_GAP}(?<!\w)(?:abrelos|abrelas|muestralos|muestralas|ouvre-les|ouvrez-les|"
    rf"montre-les|affiche-les|laat ze zien|laat me ze zien|[وف]?افتحهم|[وف]?افتحها|[وف]?اعرضهم|[وف]?اعرضها)(?!\w)|"
    rf"(?<!\w)(?:{_DOC_NOUN})(?!\w){_GAP}(?<!\w)(?:show me|let me see)(?!\w){_AFTER}|"  # "...and show me"
    rf"(?<!\w)(?:in|into|inside|en|dans)\s+word\s+(?:so|where)\s+i\s+can\s+(?:see|read|check)")
_FROM_SOURCE = re.compile(  # "open the top six articles / stories / pages / tabs": what is opened is no document
    r"(?:articles?|stor(?:y|ies)|news|pages?|tabs?|links?|sites?|websites?|noticias?|articulos?|paginas?|pestanas?|"
    r"actualites?|onglets?|nieuws\w*|artikel\w*|tabblad\w*|اخبار|خبر|مقال\w*|صفح\w*|تبويب\w*|موقع\w*)")


def wants_shown(request: str) -> bool:
    """Did the user ask to see the documents ("...and open them", "Then open all of them.", "show me the
    documents")? Only then are they opened in Word after they are written; otherwise they stay files in their
    folder."""
    text = save_place.fold(request)
    if _DOCS_THEN_SHOWN.search(text):
        return True
    for m in _SHOW_THEN_DOCS.finditer(text):
        # "open the news files"? no: a source named between the verb and "documents" means the source is opened
        head = m.group(0).split()[:5]
        if _FROM_SOURCE.search(" ".join(head[1:])) and not re.search(_DOC_NOUN, " ".join(head[1:3])):
            continue
        return True
    return False


async def _word_many(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from pathlib import Path

    from .runner import NEW_EACH

    steps = _Steps(WORD_MANY)
    specs = [d for d in args.get("documents") or [] if isinstance(d, dict)][:MANY_MAX]
    specs = [d for d in specs if d.get("title") or d.get("paragraphs") or d.get("text")]
    if not specs:
        return SkillResult(False, "Not done: give documents, each with its title and paragraphs (or text).",
                           {"done": []}, error=NO_DOCUMENTS)
    again = args.get("again") is True
    made = _made_docx(ctx.made)
    claimed: set[str] = set()
    plan: list[tuple[dict[str, Any], str, str, PureWindowsPath | None]] = []
    for i, spec in enumerate(specs):
        title = " ".join(str(spec.get("title") or "").split())
        base = safe_name(title, f"Document {i + 1}")
        before = None if again else _made_before(base, made, claimed)
        if before is not None:
            claimed.add(str(before).casefold())
        plan.append((spec, title, base, before))
    missing = [p for p in plan if p[3] is None]
    # One document alone is made in Word and shown there, as office.word_new makes one: the user asked for a
    # document, and sees it. Several are written as their files, without Word.
    as_files = len(plan) > 1

    folder: Path | None = None
    if missing:
        raw = str(args.get("folder") or "").strip()
        job = save_place.current_job()
        earlier = next((p[3] for p in plan if p[3] is not None), None)
        if earlier is not None and not raw:
            # "continue": the documents still missing go where the others of this batch are, without asking again
            if job is not None and job.folder is None and job.heard is None:
                job.folder = Path(str(earlier.parent))
            elif job is None:
                raw = str(earlier.parent)
        try:
            folder = await asyncio.to_thread(save_place.resolve, ctx, raw, kind="document", folder_only=True,
                                             mode=ctx.mode)
        except save_place.NeedPlace as exc:
            asking = save_place.asking_result(exc.question, WORD_MANY, again=exc.again)
            return SkillResult(False, asking["summary"], {**asking["data"], "done": []}, error=exc.question)
        except save_place.PlaceRefused as exc:
            return SkillResult(False, f"Refused, not done: {exc.message}", {"refused_place": True, "done": []},
                               error=exc.message)
        try:
            await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        except OSError:
            pass  # office.word_new says what is wrong with it

    documents: list[dict[str, Any]] = []
    token = NEW_EACH.set(True)  # each one is a new document, never "the document this conversation made"
    try:
        for spec, title, base, before in plan:
            if before is not None:
                documents.append({"title": title, "path": str(before), "made": "earlier"})
                continue
            assert folder is not None
            path = await asyncio.to_thread(save_place.unique, folder / f"{base}.docx")
            out = await steps.do("office.word_new", {**_doc_args(spec), "path": str(path),
                                                     **({"file_only": True} if as_files else {})})
            if not _worked(out):
                result = steps.stopped("office.word_new", out)
                result.data["documents"] = documents
                if documents:
                    result.summary += (f" {len(documents)} of the {len(plan)} documents are made (data.documents); "
                                       f"call {WORD_MANY} again with all of them: it makes only the missing ones.")
                return result
            data = _data(out)
            saved = str(data.get("path") or path)
            documents.append({"title": title, "path": saved, "document": str(data.get("document") or ""),
                              "made": "now", "verified": out.get("verified") is True,
                              "open": data.get("file_only") is not True})  # Word made it: it is open there
    finally:
        NEW_EACH.reset(token)
    now = [d for d in documents if d["made"] == "now"]
    earlier = [d for d in documents if d["made"] == "earlier"]
    on_disk = all(Path(d["path"]).is_file() for d in documents)
    if not on_disk:
        missing_files = [d["path"] for d in documents if not Path(d["path"]).is_file()]
        return SkillResult(False, "Not done: Voxling read the folder back and these files are not there: "
                           + "; ".join(missing_files) + ".", {"documents": documents, "done": steps.names},
                           error=STOPPED, verified=False)
    shown = 0
    files = [d for d in now if not d["open"]]
    if files and wants_shown(ctx.request):
        for d in files:  # only because the user asked to see them: one that will not open is still made
            out = await steps.do("office.word_open", {"path": d["path"]})
            if _worked(out):
                shown += 1
                d["open"] = True
        log.info("%s: %d of %d documents opened in Word, as asked", WORD_MANY, shown, len(files))
    open_now = sum(1 for d in now if d["open"])
    parts = []
    if now:
        parts.append(f"Made {len(now)} Word document{'s' if len(now) != 1 else ''}, each saved and read back: "
                     + "; ".join(d["path"] for d in now) + "." + _open_note(open_now, len(now), "that"))
    if earlier:
        parts.append(f"{len(earlier)} {'were' if len(earlier) != 1 else 'was'} already made earlier in this "
                     "conversation and not made again: " + "; ".join(d["path"] for d in earlier) + ".")
    parts.append(f"All {len(documents)} documents asked for exist. Tell the user the folder and the file names.")
    folders = {str(PureWindowsPath(d["path"]).parent) for d in documents}
    data = {"documents": documents, "count": len(documents), "made_now": len(now), "made_before": len(earlier),
            "paths": [d["path"] for d in documents], "shown": shown, "open": open_now}
    if len(folders) == 1:
        data["folder"] = folders.pop()
    result = steps.finish(" ".join(parts), data)
    if not now:
        result.verified = True  # nothing changed now: every file is there (read back above)
        result.seen = f"the {len(earlier)} files are in their folder"
    return result


def _open_note(open_now: int, made: int, which: str) -> str:
    """What the model is told about where the documents made now are: open in Word, or files it must not call open."""
    if open_now >= made:
        return " It is open in Word." if made == 1 else " They are open in Word."
    if open_now:
        return (f" {open_now} of them {'are' if open_now != 1 else 'is'} open in Word; the others are files in {which} "
                "folder, not opened in Word.")
    return f" They are files in {which} folder, not opened in Word: never say they are open."


def _describe_word_many(a: dict[str, Any]) -> str:
    n = len([d for d in a.get("documents") or [] if isinstance(d, dict)])
    return f"Make {n} Word document{'s' if n != 1 else ''}, each saved under its title."


def _normalize_word_many(args: dict[str, Any]) -> dict[str, Any]:
    """Each document in the shapes office.word_new takes; "docs" or "items" for documents."""
    from .office import _normalize_word_text

    if not args.get("documents"):
        for key in ("docs", "items", "files"):
            if isinstance(args.get(key), list):
                args["documents"] = args.pop(key)
                break
    docs = args.get("documents")
    if isinstance(docs, list):
        args["documents"] = [_normalize_word_text(dict(d), has_title=True, has_path=False) if isinstance(d, dict)
                             else d for d in docs]
    if not args.get("folder"):
        for key in ("path", "save_to", "location", "directory"):
            if isinstance(args.get(key), str) and args[key].strip():
                args["folder"] = args.pop(key)
                break
    return args


# --------------------------------------------------------------------------- web.articles_to_docs


ARTICLES_MAX = MANY_MAX  # stories in one job (one document each)
ARTICLES_KEY = ("web.articles_to_docs",)  # in SkillContext.opened_tabs: the stories this conversation listed
ARTICLES_KEPT_S = 30 * 60
PREPARED_KEY = ("web.articles_to_docs", "prepared")  # in SkillContext.opened_tabs: what was done while a question was open
PREPARE_S = 60.0  # finding, reading and summarising while the user is asked where to save, at most
PREPARED_S = 5 * 60  # what was prepared counts this long (the news moves on)
SITE_KEY = ("web.articles_to_docs", "site")  # in SkillContext.opened_tabs: the news site of this conversation, and whether it was opened
SITE_WAIT_S = 12.0  # a news site opened in the browser gets this long to show its stories
SITE_LOOK_S = 1.0  # ... and is looked at this often
NO_STORIES = N_("Voxling found no news stories on that page.")  # tr: why a step did not work
NO_SUMMARIES = N_("Voxling can't write the summaries right now.")  # tr: why a step did not work


def _clamp(value: Any, low: int, high: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


def _front_title() -> str:
    """The frontmost browser window's title ("" when none, or it cannot be told)."""
    from voxling.core import access

    from . import web_read

    try:
        for w in access.usable(web_read.WINDOWS()):
            app = str(getattr(w, "app", "") or "").lower().removesuffix(".exe")
            if app in web_read.BROWSER_APPS and str(getattr(w, "title", "") or "").strip():
                return str(getattr(w, "title", "") or "")
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _words_of(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]{3,}", str(text or "").casefold()))


def _like(a: str, b: str) -> bool:
    wa, wb = _words_of(a), _words_of(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.6


def _earlier_stories(memory: dict | None, args: dict[str, Any], count: int, start: int) -> dict[str, Any] | None:
    """The stories this conversation already listed for the same call, when the browser still shows that page or
    one of those stories ("continue" after a stop): web.links would read the story in front, not the list."""
    import time as _time

    if memory is None:
        return None
    held = memory.get(ARTICLES_KEY)
    if not isinstance(held, dict) or _time.monotonic() - float(held.get("when", 0.0)) > ARTICLES_KEPT_S:
        return None
    url = str(args.get("url") or "")
    if not url and held.get("site"):  # "continue" names no site: it is the one the stories came from
        url = str(held.get("url") or "")
    if (held.get("count"), held.get("start"), held.get("tab"), held.get("url")) != (count, start, str(args.get("tab") or ""), url):
        return None
    front = _front_title()
    if not front:
        return held
    names = [str(held.get("page_title") or "")] + [str(l.get("text") or "") for l in held.get("links") or []]
    names += [str(t) for t in held.get("titles") or []]
    return held if any(n and _like(front, n) for n in names) else None


# ---- where the stories come from


def _same_site(page_url: Any, site: str) -> bool:
    from .web_links import site_of

    hosts = [(urlsplit(u).hostname or "") for u in (str(page_url or ""), site)]
    return bool(hosts[0]) and site_of(hosts[0]) == site_of(hosts[1])


def _news_site(args: dict[str, Any], ctx: SkillContext) -> list[str]:
    """The front pages the user named for this request ("on Yahoo News"); none when the call names its page itself."""
    from . import news_sites

    if str(args.get("tab") or "").strip() or str(args.get("url") or "").strip():
        return []
    return news_sites.named([ctx.request, *ctx.lines])


def _preferred_site(ctx: SkillContext) -> str:
    """The news site in the user's saved preferences. Read by ``asked.preferred_news``, behind the one gate (``memory.allowed``),
    and as for an online model: the site's address is in this call's result, and which model reads that is not known here."""
    from ..brain.live.asked import preferred_news
    from ..brain.memory import LIVE_SPEC
    from . import news_sites

    try:
        return next(iter(news_sites.named(preferred_news(ctx.settings, LIVE_SPEC))), "")
    except Exception:  # noqa: BLE001 - then the user is asked
        log.debug("%s: the preferences could not be read", ARTICLES_DOCS, exc_info=True)
        return ""


async def _list_stories(steps: _Steps, args: dict[str, Any], count: int, start: int, memory: dict | None, *,
                        quiet: bool = False) -> dict[str, Any]:
    """``web.links`` for the stories. With the address of a news site (``args["url"]``) the site is read where it is: in
    the browser when it is in front, else its page is fetched, and when it does not hand its stories out that way it is
    opened in the browser and read there. ``quiet``: while the user is being asked something nothing is opened."""
    from . import news_sites

    find: dict[str, Any] = {"kind": "articles", "count": count, **({"start": start} if start > 1 else {})}
    tab, site = (str(args.get(key) or "").strip() for key in ("tab", "url"))
    if tab or not site:
        return await steps.do("web.links", {**find, **({"tab": tab} if tab else {}), **({"url": site} if site else {})})
    kept = (memory or {}).get(SITE_KEY)
    opened = isinstance(kept, dict) and kept.get("url") == site and kept.get("opened") is True
    if opened or news_sites.shown_in(await asyncio.to_thread(_front_title), site):
        out = await steps.do("web.links", find)
        # A story of that site may be in front: the links beside it are not the site's top stories.
        page = str(_data(out).get("page_url") or "")
        if _same_site(page, site) and urlsplit(page).path.count("-") < 3 and (
                _data(out).get("wall") or _worked(out) and len(_data(out).get("links") or []) >= count):
            return out
        steps.done = [d for d in steps.done if d[0] != "web.links"]
    best = await steps.do("web.links", {**find, "url": site})
    enough = _worked(best) and len(_data(best).get("links") or []) >= count
    if enough or quiet:
        return best if enough else {"ok": False, "status": "failed", "summary": "The site is read once it is open."}
    before = steps.done
    out = await steps.do("web.open", {"url": site})
    log.info("%s: the news site did not hand out %d stories by itself; opened in the browser: %s", ARTICLES_DOCS, count,
             "yes" if _worked(out) else "no")
    if not _worked(out):
        return best if _worked(best) else out
    if memory is not None:
        memory[SITE_KEY] = {"url": site, "opened": True}
    began, last = asyncio.get_running_loop().time(), out
    while asyncio.get_running_loop().time() - began < SITE_WAIT_S:
        out = await steps.do("web.links", find)
        if _worked(out) and _same_site(_data(out).get("page_url"), site):
            if len(_data(out).get("links") or []) > len(_data(best).get("links") or []) or not _worked(best):
                best = out
            if len(_data(best).get("links") or []) >= count:
                break
        elif not _worked(out):  # still loading, or a check only the user can do: looked at once more
            last = out
        await asyncio.sleep(SITE_LOOK_S)
    steps.done = [*(d for d in before if d[0] != "web.links"), ["web.open", "opened the news site"]]
    if _worked(best):
        steps.done.append(["web.links", _sentence(best.get("summary"))])
        return best
    return last if _data(last).get("wall") else {
        "ok": False, "status": "failed", "error": NO_STORIES, "data": {"links": [], "page_url": site},
        "summary": f"{urlsplit(site).hostname} is open in the browser, and no news stories were seen on it."}


async def _ask_which_site(args: dict[str, Any], ctx: SkillContext, *, place: bool, unknown: str = "") -> SkillResult:
    """No site was named and the page in front has no stories: the user chooses, once, from two or three. ``unknown``: they
    named one whose address Voxling does not know, and are told so. ``place``: the documents are made in this call, so when
    nobody said where to save them that is asked in the same question."""
    from ..brain.live.asked import OFFERS, UNKNOWN_NEWS_SITE, WHICH_NEWS_SITE, WHICH_SITE_AND_PLACE, spoken_language

    asking = await _place_first(args, ctx, []) if place else None
    if asking is not None and not asking.data.get("needs_place"):
        return asking  # a folder Voxling will not use
    question = fmt(UNKNOWN_NEWS_SITE, site=unknown) if unknown else WHICH_NEWS_SITE if asking is None else WHICH_SITE_AND_PLACE
    job = save_place.current_job()
    if asking is not None and job is not None:
        job.question = question
    offers = OFFERS.get(spoken_language(ctx.request) or "en", OFFERS["en"])
    log.info("%s: %s: asking which site%s", ARTICLES_DOCS, "the news site they named is not one Voxling knows" if unknown else
             "no news site named, and no stories on the page in front", "" if asking is None else ", and where to save")
    if unknown:
        return SkillResult(
            False, f'Not started: Voxling does not know the address of "{unknown}", and the page in front is not that site. Tell the user so and '
            f'ask, in their language: "{question}"' + (" Ask in the same breath where to save the documents: nobody said." if asking is not None else "")
            + f" Then wait, and call {ARTICLES_DOCS} again with the same arguments: Voxling takes the address or the site from their answer. "
            "Never guess its address, and never use the page in front instead.",
            {"ask_user": True, "question": question, "which_site": True, "done": [], **({"needs_place": True} if asking is not None else {})},
            error=question)
    return SkillResult(
        False, "Not started: the user named no news site, and the page in front of them shows no news stories. Ask them now, in their "
        f'language, in one short question: "{question}" Offer two or three with a few words of reason each, such as {offers}. Then wait, and '
        f"call {ARTICLES_DOCS} again with the same arguments: Voxling takes the site from their answer. When they leave it to you, or name one "
        "by its number or a name Voxling may not know, give that site's address in url. Never pick one yourself before that. If they "
        "chose one already, do not ask: call again now with its address in url.",
        {"ask_user": True, "question": question, "which_site": True, "done": [], **({"needs_place": True} if asking is not None else {})},
        error=question)


async def _articles_to_docs(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    import time as _time

    from . import news_sites, web_links

    steps = _Steps(ARTICLES_DOCS)
    memory = ctx.opened_tabs if isinstance(ctx.opened_tabs, dict) else None
    named = [str(u).strip() for u in args.get("urls") or [] if str(u).strip()][:ARTICLES_MAX]
    if named:
        return await _articles_named(steps, args, ctx, named, memory)
    count = _clamp(args.get("count"), 1, ARTICLES_MAX, 0)
    start = _clamp(args.get("start"), 1, 500, 1)
    documents = [d for d in args.get("documents") or [] if isinstance(d, dict)]
    if documents:
        return await _articles_write(steps, args, ctx, count, documents, memory)
    count = count or 5
    # The whole job in this call: the user's text model writes the summaries (skills.summarize). Without one, or
    # when the user asked only to open or read them, the live model writes them into a second call (documents).
    why_not = "only opening and reading was asked" if args.get("only_read") is True else summarize.check(ctx)
    sites = _news_site(args, ctx)
    if len(sites) > 1:
        return SkillResult(False, f"Not done: this call reads one news site, and the user named {len(sites)}: {', '.join(sites)}. Call it once "
                           "for each, with url set to the site and count to how many they want from it.", {"sites": sites, "done": []},
                           error=NO_STORIES)
    named_site = bool(sites)
    if named_site:
        args = {**args, "url": sites[0]}
    held = _earlier_stories(memory, args, count, start)
    ready: _Prepared | None = None
    in_front: dict[str, Any] | None = None  # the stories on the page in front, found before anything is asked
    open_source = (held is None and bool(ctx.request) and not any(str(args.get(k) or "").strip() for k in ("tab", "url"))
                   and not news_sites.speaks_of_the_page(ctx.request) and not _being_prepared(memory, args, count, start))
    unknown = news_sites.unknown_name(ctx.request) if open_source else ""
    if unknown:  # "open Example News": in front, it is used as it is; else no other page stands in for it
        if not news_sites.in_title(await asyncio.to_thread(_front_title), unknown):
            return await _ask_which_site(args, ctx, place=not why_not, unknown=unknown)
    elif open_source:
        # No word of where from. Looked at before anything is asked, so the site and the place are one question.
        out = await steps.do("web.links", {"kind": "articles", "count": count, **({"start": start} if start > 1 else {})})
        if _worked(out) and _data(out).get("links"):
            in_front = _data(out)
        elif not _data(out).get("wall"):
            kept_site = memory.get(SITE_KEY) if memory is not None else None
            known = str((kept_site or {}).get("url") or "") or await asyncio.to_thread(_preferred_site, ctx)
            if not known and news_sites.chosen_otherwise([ctx.request, *ctx.lines]):
                return SkillResult(False, "Not done: the page in front shows no news stories, and the user chose the site without its name (\"the "
                                   f"second one\", \"you pick\"). Do not ask again: call {ARTICLES_DOCS} again now with url set to the address of "
                                   "the site they chose from what was offered (the first one offered when they left it to you).", {"done": []},
                                   error=NO_STORIES)
            if not known:
                return await _ask_which_site(args, ctx, place=not why_not)
            args, named_site = {**args, "url": known}, True
            held = _earlier_stories(memory, args, count, start)
    if named_site and memory is not None and (memory.get(SITE_KEY) or {}).get("url") != args["url"]:
        memory[SITE_KEY] = {"url": args["url"], "opened": False}  # not asked for again in this conversation
    if not why_not:
        asking = await _place_first(args, ctx, (held or {}).get("made_paths") or [])
        if asking is not None:
            # Only the saving waits for the answer: the stories are found, read and summarised meanwhile.
            if asking.data.get("needs_place"):
                _prepare_meanwhile(asking, args, ctx, count, start, memory, held or in_front)
            return asking
        ready = await _prepared(memory, args, count, start)

    if ready is not None:
        links, page = [dict(l) for l in ready.links], dict(ready.page)
        steps.done.append(["web.links", f"found {len(links)} stories on the page, in screen order"])
    elif held is not None:
        links = [dict(l) for l in held.get("links") or []]
        page = {"page_url": held.get("page_url", ""), "page_title": held.get("page_title", "")}
        steps.done.append(["web.links", f"the {len(links)} stories listed earlier in this conversation"])
    else:
        out = {"ok": True, "status": "done", "data": in_front} if in_front is not None else await _list_stories(
            steps, args, count, start, memory)
        if _data(out).get("wall"):
            return steps.stopped("web.links", out)
        if not _worked(out):
            return steps.stopped("web.links", out, error=out.get("error") or NO_STORIES,
                                 why=_sentence(out.get("summary")) + " Never make up an article's address.")
        found = _data(out)
        links = [l for l in found.get("links") or [] if isinstance(l, dict) and l.get("url")]
        page = {"page_url": found.get("page_url", ""), "page_title": found.get("page_title", "")}
        steps.said(f"found {len(links)} stories on the page, in screen order")
    if not links:
        return steps.stopped("web.links", {"status": "failed"}, error=NO_STORIES,
                             why="the page has no links that look like news stories. Never make up an address: ask "
                                 "the user which stories they mean.")
    urls = [str(l["url"]) for l in links]
    data: dict[str, Any] = {"asked": count, "found": len(links), "links": links, **page}
    said: list[str] = [f"Found {len(links)} of the {count} stories asked for, in the order they show on the page."
                       if len(links) < count else f"Found the top {len(links)} stories on the page."]

    if args.get("open_tabs", True) is not False:
        out = await steps.do("web.open", {"urls": urls})
        if not _worked(out):
            return steps.stopped("web.open", out)
        opened = _data(out)
        data["tabs_verified"] = out.get("verified")
        said.append(_sentence(out.get("summary")))
        if opened.get("not_seen"):
            data["tabs_not_seen"] = opened["not_seen"]

    hints = {u: str(l.get("text") or "") for u, l in zip(urls, links)}
    out = {"ok": True, "status": "done", "summary": ""}
    if ready is not None and len(ready.pages) == len(links):
        # Read while the question was open. A page the site would not hand out then is read now, from its tab.
        pages = [dict(p) for p in ready.pages]
        again = [i for i, p in enumerate(pages) if not p.get("text")] if "tabs_verified" in data else []
        steps.done.append(["web.read", f"read {sum(1 for p in pages if p.get('text'))} of {len(pages)} pages"])
        if again:
            out, fresh = await _read_pages(steps, [str(pages[i].get("url") or urls[i]) for i in again], hints)
            for i, p in zip(again, fresh):
                if p.get("text"):
                    pages[i] = {**p, "n": pages[i].get("n", i + 1)}
    else:
        out, pages = await _read_pages(steps, urls, hints)
    good = [p for p in pages if p.get("text")]
    bad = [p for p in pages if not p.get("text")]
    for i, p in enumerate(pages):
        if i < len(links):
            p["headline"] = str(links[i].get("text") or p.get("headline") or "")
    if not good and "tabs_verified" in data:
        # The stories' own tabs may show the check the front page did not: the user is asked, and the same stories go on.
        wall, front = await asyncio.to_thread(web_links.wall_in_front)
        if wall:
            if memory is not None:
                memory[ARTICLES_KEY] = {"when": _time.monotonic(), "count": count, "start": start, "site": named_site,
                                        "tab": str(args.get("tab") or ""), "url": str(args.get("url") or ""),
                                        "links": links, "titles": [front.title], "read": 0, "not_read": [], **page}
            asked = web_links.wall_result(wall, front)
            return steps.stopped("web.read", {"status": "asking", "summary": asked.summary, "data": asked.data,
                                              "error": asked.error})
    if not good:
        return steps.stopped("web.read", out, why="none of the stories could be read: "
                             + "; ".join(f"\"{p.get('headline')}\" ({p.get('why')})" for p in bad)
                             + ". Tell the user which, by headline. Never make up their text.")
    data.update(pages=good, read=len(good))
    if bad:
        data["not_read"] = [{"n": p.get("n"), "headline": p.get("headline"), "host": p.get("host"),
                             "why": p.get("why")} for p in bad]
        said.append(f"Read {len(good)} of {len(pages)}; not read: "
                    + "; ".join(f"\"{p.get('headline')}\" ({p.get('why')})" for p in bad)
                    + ". Tell the user which, by headline.")
    else:
        said.append(f"Read all {len(good)}.")
    kept: dict[str, Any] = {}
    if memory is not None:
        earlier = memory.get(ARTICLES_KEY) if held is not None else None
        kept = {"when": _time.monotonic(), "count": count, "start": start, "site": named_site,
                "tab": str(args.get("tab") or ""), "url": str(args.get("url") or ""),
                "links": links, "titles": [str(p.get("title") or "") for p in good],
                "read": len(good), "not_read": data.get("not_read", []), **page}
        if isinstance(earlier, dict):  # "continue": the summaries and documents already made stay counted
            for key in ("summaries", "made_paths"):
                if earlier.get(key):
                    kept[key] = earlier[key]
        if ready is not None and ready.summaries:  # written while the question was open
            kept["summaries"] = {**(kept.get("summaries") or {}), **ready.summaries}
        memory[ARTICLES_KEY] = kept
    if not why_not:
        return await _articles_summarised(steps, args, ctx, count, good, data, said, kept)
    log.info("%s: the live model writes the summaries (%s)", ARTICLES_DOCS, why_not)
    return _articles_for_the_model(steps, count, data, said)


async def _read_pages(steps: _Steps, urls: list[str], hints: dict[str, str]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``web.read`` of these stories: its result, and its pages (one that only shows "verify you are human" is no
    story: it counts as not read)."""
    from . import web_links, web_read

    token = web_read.HINTS.set({u: hints.get(u, "") for u in urls})
    try:
        out = await steps.do("web.read", {"urls": urls})
    finally:
        web_read.HINTS.reset(token)
    pages = [p for p in _data(out).get("pages") or [] if isinstance(p, dict)]
    for p in pages:  # a tab that shows "verify you are human" has text too, and it is no story
        text = str(p.get("text") or "")
        if text and len(text) < 1200 and web_links.wall_of(str(p.get("url") or ""), str(p.get("title") or ""), text, 0) == "human":
            p.update(text="", ok=False, why="the site shows a check that only the user can do")
    return out, pages


# ---- while the user is asked where to save


class _Prepared:
    """What one ``web.articles_to_docs`` call got ready while its question was open: the stories found, the pages read
    and the summaries written. Nothing here changes anything the user can see, and nothing is saved.

    Each part is put here when it is complete (the list of stories, then every page, then each summary as it
    comes), so when the time runs out the call after the answer goes on from there and does nothing twice."""

    def __init__(self, key: tuple) -> None:
        import time as _time

        self.key = key
        self.when = _time.monotonic()
        self.task: asyncio.Task | None = None
        # "" still at it | ok | part (the time ran out: what is here is complete as far as it goes) |
        # no (the call does the work itself, and says what is wrong) | stopped (the user stopped or went on)
        self.outcome = ""
        self.links: list[dict[str, Any]] = []
        self.page: dict[str, Any] = {}
        self.pages: list[dict[str, Any]] = []  # all of them, or none
        self.summaries: dict[str, Any] = {}  # url -> {title, paragraphs}
        self.took = 0.0

    def stop(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()


def _being_prepared(memory: dict | None, args: dict[str, Any], count: int, start: int) -> bool:
    """Were this call's stories found while its question was open?"""
    prep = memory.get(PREPARED_KEY) if memory is not None else None
    return isinstance(prep, _Prepared) and prep.key == _prep_key(args, count, start) and prep.outcome not in ("no", "stopped")


def _prep_key(args: dict[str, Any], count: int, start: int) -> tuple:
    return (count, start, str(args.get("tab") or ""), str(args.get("url") or ""),
            " ".join(str(args.get("language") or "").split()).casefold())


def _prepare_meanwhile(asking: SkillResult, args: dict[str, Any], ctx: SkillContext, count: int, start: int,
                       memory: dict | None, held: dict[str, Any] | None) -> None:
    """Start finding, reading and summarising the stories now, while the user is asked where to save them (once for
    a question: a call that comes again before the answer finds it running)."""
    import time as _time

    from .runner import MEANWHILE, STEP

    hold = MEANWHILE.get()  # the runner: it ends the task when the user stops, leaves or asks for something else
    if memory is None or ctx.mode not in ("background", "drive") or STEP.get() is None or hold is None:
        return
    if str(args.get("tab") or "").strip():
        # web.links reads a named tab by selecting it, and selects the one before again: the user would see their
        # browser move while they are being asked. Nothing is done behind the question then.
        return
    key = _prep_key(args, count, start)
    prep = memory.get(PREPARED_KEY)
    if not (isinstance(prep, _Prepared) and prep.key == key and prep.outcome != "stopped"
            and _time.monotonic() - prep.when <= PREPARED_S):
        if isinstance(prep, _Prepared):
            prep.stop()
        prep = memory[PREPARED_KEY] = _Prepared(key)
        prep.task = asyncio.get_running_loop().create_task(_prepare(prep, args, ctx, count, start, held, memory),
                                                           name="voxling-articles-prepare")
        hold(prep.task)
        log.info("%s: finding, reading and summarising while the user is asked where to save", ARTICLES_DOCS)
    if prep.outcome != "no":
        asking.summary += (" Meanwhile Voxling already finds and reads the stories and writes the summaries: only "
                           "the saving waits for the answer, so nothing is made yet.")
        asking.data["preparing"] = True


async def _prepare(prep: _Prepared, args: dict[str, Any], ctx: SkillContext, count: int, start: int,
                   held: dict[str, Any] | None, memory: dict | None = None) -> None:
    """The task behind ``_prepare_meanwhile``: at most ``PREPARE_S``, never a question and never a change. Its
    steps go through the runner like any step, but with no way to ask (``runner.QUIET``): one that needs the user's
    yes is not done here, and the call after the answer does the work itself. The runner holds the task and
    cancels it when the user stops, the conversation ends or they ask for something else."""
    import time as _time

    from ..brain.receipt import CURRENT
    from . import progress
    from .runner import QUIET

    QUIET.set(True)  # this task has its own copy of the context: none of this reaches the call that started it
    CURRENT.set(None)  # the job that asked has ended: its receipt is not written to from here (reading changes nothing)
    began = _time.perf_counter()
    try:
        with progress.listening(_unheard):  # the call these lines belonged to has answered
            prep.outcome = await asyncio.wait_for(_prepare_steps(prep, args, ctx, count, start, held, memory), PREPARE_S)
    except asyncio.TimeoutError:
        prep.outcome = "part" if prep.links else "no"  # what is complete stays: the call goes on from there
    except asyncio.CancelledError:
        prep.outcome = "stopped"
        raise
    except Exception as exc:  # noqa: BLE001 - the call after the answer does the work itself
        log.info("%s: preparing failed (%s)", ARTICLES_DOCS, type(exc).__name__)
        prep.outcome = "no"
    finally:
        prep.took = _time.perf_counter() - began
        log.info("%s: prepared while the question was open: %s in %.1f s (%d stories, %d read, %d summaries)",
                 ARTICLES_DOCS, prep.outcome or "stopped", prep.took, len(prep.links),
                 sum(1 for p in prep.pages if p.get("text")), len(prep.summaries))


def _unheard(_line: str) -> None:
    return None


async def _prepare_steps(prep: _Prepared, args: dict[str, Any], ctx: SkillContext, count: int, start: int,
                         held: dict[str, Any] | None, memory: dict | None = None) -> str:
    steps = _Steps(ARTICLES_DOCS)
    if held is not None:
        links = [dict(l) for l in held.get("links") or []]
        page = {"page_url": held.get("page_url", ""), "page_title": held.get("page_title", "")}
    else:
        out = await _list_stories(steps, args, count, start, memory, quiet=True)
        if not _worked(out) or _data(out).get("wall"):
            return "no"
        found = _data(out)
        links = [l for l in found.get("links") or [] if isinstance(l, dict) and l.get("url")]
        page = {"page_url": found.get("page_url", ""), "page_title": found.get("page_title", "")}
    if not links:
        return "no"
    urls = [str(l["url"]) for l in links]
    prep.links, prep.page = links, page  # the list is complete: it stays, whatever happens to the rest
    _out, pages = await _read_pages(steps, urls, {u: str(l.get("text") or "") for u, l in zip(urls, links)})
    for i, p in enumerate(pages):
        if i < len(links):
            p["headline"] = str(links[i].get("text") or p.get("headline") or "")
    if len(pages) != len(urls):
        return "ok"  # the list is ready; the call reads the pages
    prep.pages = pages
    good = [p for p in pages if p.get("text")]
    if not good:
        return "ok"  # none read: the call reads them from their tabs
    done = dict((held or {}).get("summaries") or {})
    todo = [p for p in good if str(p.get("url") or "") not in done]

    def written(i: int, s: summarize.Summary) -> None:  # each as it comes: one the time runs out on costs only itself
        url = str(todo[i].get("url") or "")
        prep.summaries[url] = {"title": s.title, "paragraphs": [*s.paragraphs, {"style": "Normal", "text": url}]}

    try:
        await summarize.summarize(
            [(str(p.get("headline") or p.get("title") or ""), str(p.get("text") or "")) for p in todo], ctx,
            language=str(args.get("language") or ""), kind="article", each=written)
    except summarize.Unavailable:
        pass  # the stories and their text are ready; the call sees to the summaries
    return "ok"


async def _prepared(memory: dict | None, args: dict[str, Any], count: int, start: int) -> _Prepared | None:
    """What was got ready for this same call while its question was open (waited for, if it is still at it), or
    None: nothing was, it is for another call, it is old, it was stopped, or not even the stories were found."""
    import time as _time

    prep = memory.pop(PREPARED_KEY, None) if memory is not None else None
    if not isinstance(prep, _Prepared):
        return None
    if prep.key != _prep_key(args, count, start) or _time.monotonic() - prep.when > PREPARED_S:
        prep.stop()
        return None
    if prep.task is not None and not prep.task.done():
        from . import progress

        progress.step("Finish reading the stories")
        try:
            await asyncio.wait_for(asyncio.shield(prep.task), PREPARE_S)
        except asyncio.CancelledError:
            prep.stop()
            raise
        except Exception:  # noqa: BLE001 - it took too long or failed: the call does the work itself
            prep.stop()
            return None
    if prep.outcome not in ("ok", "part") or not prep.links:
        return None
    log.info("%s: the answer came; %d stories, %d pages and %d summaries were ready (%s, %.1f s of work while the "
             "question was open)", ARTICLES_DOCS, len(prep.links), len(prep.pages), len(prep.summaries),
             "all of it" if prep.outcome == "ok" else "the time ran out", prep.took)
    return prep


async def _articles_named(steps: _Steps, args: dict[str, Any], ctx: SkillContext, urls: list[str],
                          memory: dict | None) -> SkillResult:
    """Exactly these pages, one document each: what a job had not made at its end (``one_each.documents_todo``). Nothing is
    listed or opened, and the stories listed earlier in this conversation stay the ones "continue" means."""
    titles = [str(t or "") for t in args.get("titles") or []] + [""] * len(urls)
    known = memory.get(ARTICLES_KEY) if memory is not None and isinstance(memory.get(ARTICLES_KEY), dict) else {}
    why_not = summarize.check(ctx)
    if why_not:
        return steps.stopped("summaries", {"status": "failed", "summary": f"Voxling can't write the summaries now ({why_not})."},
                             error=NO_SUMMARIES)
    asking = await _place_first(args, ctx, [])
    if asking is not None:
        return asking
    token = _hints().set(dict(zip(urls, titles)))
    try:
        out = await steps.do("web.read", {"urls": urls})
    finally:
        _hints().reset(token)
    pages = [p for p in _data(out).get("pages") or [] if isinstance(p, dict)]
    for i, p in enumerate(pages):
        p["headline"] = (titles[i] if i < len(urls) else "") or str(p.get("headline") or "")
    good = [p for p in pages if p.get("text")]
    bad = [{"n": p.get("n"), "url": p.get("url"), "headline": p.get("headline"), "why": p.get("why")} for p in pages if not p.get("text")]
    if not good:
        return steps.stopped("web.read", out, why="none of these pages could be read: "
                             + "; ".join(f"\"{p['headline'] or p['url']}\" ({p['why']})" for p in bad) + ".")
    links = [{"n": i + 1, "text": titles[i], "url": u} for i, u in enumerate(urls)]
    data: dict[str, Any] = {"asked": len(urls), "found": len(urls), "links": links, "read": len(good)}
    if bad:
        data["not_read"] = bad
    kept = {"count": len(urls), "links": links, "read": len(good), "not_read": bad, "summaries": dict(known.get("summaries") or {})}
    result = await _articles_summarised(steps, args, ctx, len(urls), good, data, [f"Read {len(good)} of {len(urls)} pages."], kept)
    if known and result.data.get("paths"):
        known["made_paths"] = list(dict.fromkeys([*known.get("made_paths", []), *result.data["paths"]]))
    return result


def _hints() -> Any:
    from . import web_read

    return web_read.HINTS


def _articles_for_the_model(steps: _Steps, count: int, data: dict[str, Any], said: list[str]) -> SkillResult:
    """The two-call way: the pages go back to the live model, which writes the summaries into the next call."""
    said.append("Nothing is in Word yet. Write one summary per page in data.pages (in the user's language), then call "
                f"{ARTICLES_DOCS} again with documents: one {{title, paragraphs}} per page, in this order, and "
                f"count {count}. Do not call web.links, web.open or web.read again for them.")
    data["next"] = "write the summaries, then call again with documents"
    return steps.finish(" ".join(s for s in said if s), data)


async def _place_first(args: dict[str, Any], ctx: SkillContext, made: list[str]) -> SkillResult | None:
    """Ask "where should I save them?" before anything is opened or read (the answer comes back as the same
    call again); None when the place is settled or nothing needs asking. ``made``: the documents this job made
    before ("continue"): the rest go where they are, without asking again."""
    from pathlib import Path

    raw = str(args.get("folder") or "").strip()
    job = save_place.current_job()
    if made and not raw:
        if job is not None and job.folder is None and job.heard is None:
            job.folder = Path(str(PureWindowsPath(made[0]).parent))
        elif job is None:
            raw = str(PureWindowsPath(made[0]).parent)
    try:
        await asyncio.to_thread(save_place.resolve, ctx, raw, kind="document", folder_only=True, mode=ctx.mode)
    except save_place.NeedPlace as exc:
        asking = save_place.asking_result(exc.question, ARTICLES_DOCS, again=exc.again)
        return SkillResult(False, asking["summary"], {**asking["data"], "done": []}, error=exc.question)
    except save_place.PlaceRefused as exc:
        return SkillResult(False, f"Refused, not done: {exc.message}", {"refused_place": True, "done": []},
                           error=exc.message)
    return None


def _gist(summary: dict[str, Any]) -> str:
    for p in summary.get("paragraphs") or []:
        text = " ".join(str(p.get("text") or "").split())
        if text and not text.startswith(("http://", "https://")):
            first = re.split(r"(?<=[.!?。؟])\s", text, maxsplit=1)[0]
            return first if len(first) <= 160 else first[:157].rsplit(" ", 1)[0] + "..."
    return ""


async def _articles_summarised(steps: _Steps, args: dict[str, Any], ctx: SkillContext, count: int,
                               good: list[dict[str, Any]], data: dict[str, Any], said: list[str],
                               kept: dict[str, Any]) -> SkillResult:
    """Each page summarised by the user's text model, then one Word document each, checked."""
    done: dict[str, Any] = dict(kept.get("summaries") or {})  # url -> {title, paragraphs}: made earlier
    todo = [p for p in good if str(p.get("url") or "") not in done]
    try:
        made = await summarize.summarize(
            [(str(p.get("headline") or p.get("title") or ""), str(p.get("text") or "")) for p in todo], ctx,
            language=str(args.get("language") or ""), kind="article")
    except summarize.Unavailable as exc:
        log.info("%s: no summaries (%s); the live model writes them", ARTICLES_DOCS, exc)
        return _articles_for_the_model(steps, count, data, said)
    for p, s in zip(todo, made):
        if s is not None:
            url = str(p.get("url") or "")
            done[url] = {"title": s.title, "paragraphs": [*s.paragraphs, {"style": "Normal", "text": url}]}
    if done:
        kept["summaries"] = done
    docs = [done[str(p.get("url") or "")] for p in good if str(p.get("url") or "") in done]
    missed = [p for p in good if str(p.get("url") or "") not in done]
    if not docs:
        return _articles_for_the_model(steps, count, data, said + [
            "The text model wrote no summary (it did not answer in time)."])
    steps.done.append(["summaries", f"wrote {len(docs)} summaries of {len(good)} pages"])
    out = await _articles_write(steps, {k: v for k, v in args.items() if k in ("folder", "again")}, ctx, count,
                                docs, {ARTICLES_KEY: kept} if kept else None)
    if not out.ok:
        out.data.setdefault("links", data.get("links"))
        return out
    if kept:
        kept["made_paths"] = list(dict.fromkeys([*kept.get("made_paths", []), *out.data.get("paths", [])]))
    # Each summary with its page and the document it went into, for a later step of this conversation ("email
    # them with a short summary"): that step reads no file back and asks no model again.
    # Only for a document written now: one made earlier (the same title, not written again) holds the summary of
    # then, and that is the one kept with it.
    lang = summarize.language_name(str(args.get("language") or ""), ctx.settings)
    sources = [str(p.get("url") or "") for p in good if str(p.get("url") or "") in done]
    fresh = [(url, doc, str(file["path"])) for url, doc, file in zip(sources, docs, out.data.get("documents") or [])
             if isinstance(file, dict) and file.get("path") and file.get("made") == "now"]
    stamps = await asyncio.to_thread(lambda: [summarize.stamp_of(path) for _u, _d, path in fresh])
    for (url, doc, path), stamp in zip(fresh, stamps):
        body = [p for p in doc.get("paragraphs") or [] if str(p.get("text") or "") != url]
        summarize.keep(ctx.opened_tabs, url, summarize.Summary(str(doc.get("title") or ""), body), lang,
                       file=path, stamp=stamp)
    result = out.data
    for key in ("links", "page_url", "page_title", "found", "tabs_verified", "tabs_not_seen", "not_read", "read"):
        if key in data:
            result[key] = data[key]
    result["gists"] = [g for g in (_gist(d) for d in docs) if g]
    head = " ".join(s for s in said if s)
    out.summary = f"{head} {out.summary}"
    if missed:
        result["pages"] = [{k: p.get(k) for k in ("n", "url", "headline", "title", "text")} for p in missed]
        out.summary += (f" The text model wrote no summary for {len(missed)} of them: write one for each page in "
                        f"data.pages, then call {ARTICLES_DOCS} again with documents (only those) and count "
                        f"{count}.")
    else:
        folder = result.get("folder") or "their folder"
        out.summary += (f" Tell the user in one or two short sentences that the {len(docs)} documents, one summary "
                        f"each, are in {folder}; data.gists has one line per story if they ask what the stories "
                        "say.")
    return out


async def _articles_write(steps: _Steps, args: dict[str, Any], ctx: SkillContext, count: int,
                          documents: list[dict[str, Any]], memory: dict | None) -> SkillResult:
    from pathlib import Path

    held = memory.get(ARTICLES_KEY) if memory is not None else None
    held = held if isinstance(held, dict) else {}
    asked = count or int(held.get("count") or 0) or len(documents)
    many: dict[str, Any] = {"documents": documents[:MANY_MAX]}
    for key in ("folder",):
        if str(args.get(key) or "").strip():
            many[key] = str(args[key]).strip()
    if args.get("again") is True:
        many["again"] = True
    out = await steps.do(WORD_MANY, many)
    if not _worked(out):
        return steps.stopped(WORD_MANY, out)
    made = _data(out)
    docs = [d for d in made.get("documents") or [] if isinstance(d, dict)]
    on_disk = [d for d in docs if Path(str(d.get("path") or "")).is_file()]
    # Documents this job made in an earlier call (its text model wrote the others) count too.
    mine = {str(d.get("path") or "").casefold() for d in on_disk}
    for path in held.get("made_paths") or []:
        if str(path).casefold() not in mine and Path(str(path)).is_file():
            on_disk.append({"title": PureWindowsPath(str(path)).stem, "path": str(path), "made": "earlier"})
            mine.add(str(path).casefold())
    data: dict[str, Any] = {"asked": asked, "made": len(on_disk), "documents": docs,
                            "paths": [d["path"] for d in on_disk]}
    if made.get("folder"):
        data["folder"] = made["folder"]
    said = [_sentence(out.get("summary"))]
    if made.get("made_now"):  # said here too: the line above is cut short when the paths are long
        said.append(_open_note(int(made.get("open") or 0), int(made["made_now"]), "their").strip())
    if len(on_disk) < asked:
        missing = asked - len(on_disk)
        data["missing"] = missing
        names = [str(n.get("headline") or "") for n in held.get("not_read") or [] if isinstance(n, dict)]
        said.append(f"{asked} documents were asked for and {len(on_disk)} exist: {missing} "
                    f"{'is' if missing == 1 else 'are'} missing"
                    + (f" (not read: {'; '.join(n for n in names if n)})" if any(names) else "")
                    + ". Tell the user exactly that; never say all of them are done.")
    else:
        said.append(f"Checked: all {asked} documents asked for exist, each read back.")
    result = steps.finish(" ".join(s for s in said if s), data)
    if len(on_disk) < asked:
        result.verified = False
    return result


def _describe_articles(a: dict[str, Any]) -> str:
    docs = [d for d in a.get("documents") or [] if isinstance(d, dict)]
    if docs:
        return f"Make {len(docs)} Word document{'s' if len(docs) != 1 else ''}, one per news story, each saved under its title."
    n = _clamp(a.get("count"), 1, ARTICLES_MAX, 5)
    site = (urlsplit(str(a.get("url") or "")).hostname or "").removeprefix("www.")
    where = f' on the tab "{str(a["tab"])[:60]}"' if a.get("tab") else f" on {site}" if site else ""  # else: the site they named
    tabs = " in new tabs" if a.get("open_tabs", True) is not False else ""
    if a.get("urls"):
        n = len(a["urls"])
        return f"Make the {n} missing document{'s' if n != 1 else ''}, one per page, with a summary each."
    return f"Find the top {n} news stories{where}, open them{tabs} and read them."


def _normalize_articles(args: dict[str, Any]) -> dict[str, Any]:
    """The documents in the shapes office.word_many takes; "n" or "number" for count; "summarize": true is what it
    does anyway (false: only open and read them)."""
    for key in ("summarize", "summarise", "summary", "summaries"):
        if isinstance(args.get(key), bool):
            if not args.pop(key):
                args.setdefault("only_read", True)
    for key in ("n", "number", "how_many", "top"):
        if "count" not in args and isinstance(args.get(key), (int, str)):
            args["count"] = args.pop(key)
    if isinstance(args.get("count"), str) and args["count"].strip().isdigit():
        args["count"] = int(args["count"].strip())
    return _normalize_word_many(args) if args.get("documents") or any(
        isinstance(args.get(k), list) for k in ("docs", "items", "files")) else args


# --------------------------------------------------------------------------- registration


_TYPE = {"type": "string", "enum": sorted(TYPES), "description": "The kind of file."}
_NAME = {"type": "string", "maxLength": 200, "description": "Words from its name, as the user said them."}
_FOLDER = {"type": "string", "maxLength": 1024,
           "description": "Where the user said it is: Downloads, Desktop, Documents, a full path, or current "
                          "folder (the one open in File Explorer). Default: the user's folder."}
_PARAS = {"type": "array", "description": "Paragraphs in order. style: Title, Subtitle, Heading 1-4, Normal, "
                                          "List Bullet, List Number or Quote (default Normal).",
          "items": {"type": "object", "properties": {"style": {"type": "string"}, "text": {"type": "string"}},
                    "required": ["text"], "additionalProperties": False}}
_ADDRESSES = {"type": "array", "items": {"type": "string", "minLength": 2, "maxLength": 254}, "maxItems": 20}
_LANGUAGE = {"type": "string", "maxLength": 40,
             "description": "The language to write the summary in: the user's, or the one they asked for (e.g. ar)."}


def _chain(name: str, summary: str, params: dict[str, Any], do: Any, describe: Any, timeout_s: float,
           normalize: Any = None) -> FunctionSkill:
    skill = FunctionSkill(name, summary, params, do, describe, lambda a, ctx: SAFE, read_only=True)
    skill.timeout_s = timeout_s  # type: ignore[attr-defined] - its steps' own time, and the user's answers
    if normalize is not None:
        skill.normalize = normalize  # type: ignore[attr-defined]
    return register(skill)


_chain(
    FIND_READ,
    "Find a file the user names, open it in front of them and return its text, all in one call (Word, Excel, "
    "PowerPoint, text; a PDF only opens). Several matches: a list to ask from.",
    {"type": "object", "properties": {
        "name": _NAME, "type": _TYPE, "folder": _FOLDER,
        "path": {"type": "string", "maxLength": 1024, "description": "The file, when known: no search."},
        "open": {"type": "boolean", "default": True, "description": "false: read it without showing it."},
    }, "additionalProperties": False},
    _find_and_read, _describe_find_read, 240.0)

_chain(
    EXCEL_WORD,
    "Excel to Word in one call: open the workbook if needed, add (chart) or change (chart_update) a chart, read "
    "the data, and make a new Word document with a summary of it (summary true: Voxling writes it; or your own "
    "title and paragraphs); path saves it.",
    {"type": "object", "properties": {
        "workbook": {"type": "string", "maxLength": 1024,
                     "description": "An open workbook's name, or the file (name or path). Default: the active one."},
        "chart": {"type": "object", "description": "Add a chart: office.excel_chart's arguments, e.g. "
                                                   "{\"type\":\"line\",\"title\":\"Sales\"}."},
        "chart_update": {"type": "object", "description": "Change the existing chart: office.excel_chart_update's "
                                                          "arguments."},
        "title": {"type": "string", "description": "The Word document's title."},
        "paragraphs": _PARAS,
        "text": {"type": "string", "description": "Plain text; each line becomes a paragraph."},
        "path": {"type": "string", "maxLength": 1024,
                 "description": "Only when the user asks to save it: a file name; Voxling puts it where they want."},
        "sheet": {"type": "string", "maxLength": 100},
        "range": {"type": "string", "maxLength": 100, "description": "e.g. A1:D20. Default: the used range."},
        "summary": {"type": "boolean", "description": "true: Voxling summarises the data itself into the "
                                                      "document (no title or paragraphs needed)."},
        "language": _LANGUAGE,
    }, "additionalProperties": False},
    _excel_to_word, _describe_excel_word, 360.0, _normalize_excel_word)

_chain(
    MAIL_FILES,
    "Draft one email with files. In one call it finds each file in find, adds attachments (full paths, or "
    "the name of a document Voxling just made), with summary true puts a summary of the files in the body, then "
    "opens the Gmail or Outlook draft. Never sends.",
    {"type": "object", "properties": {
        "service": {"type": "string", "enum": ["gmail", "outlook"]},
        "find": {"type": "array", "maxItems": 10, "description": "Files to find, each as the user said it.",
                 "items": {"type": "object", "properties": {"name": _NAME, "type": _TYPE, "folder": _FOLDER},
                           "additionalProperties": False}},
        "attachments": {"type": "array", "maxItems": 10,
                        "items": {"type": "string", "minLength": 1, "maxLength": 1024}},
        "to": _ADDRESSES,
        "subject": {"type": "string", "maxLength": 300, "description": mail_subject.FIELD},
        "body": {"type": "string", "description": "Light Markdown (## heading, - points, **bold**), any length."},
        "cc": _ADDRESSES, "bcc": _ADDRESSES,
        "on_the_web": {"type": "boolean", "description": "Outlook only: Outlook on the web, not on this PC."},
        "save": {"type": "boolean", "description": "The user asked to save the file too (\"save it and attach "
                                                   "it\"): each attached document open in Word, Excel or PowerPoint "
                                                   "is saved first."},
        "summary": {"type": "boolean", "description": "true: Voxling reads the attached files and writes a summary "
                                                      "of them into the body (after body, if given)."},
        "language": _LANGUAGE,
    }, "required": ["service"], "additionalProperties": False},
    _mail_with_files, _describe_mail, 360.0, _normalize_mail)

_chain(
    WORD_MANY,
    "Several new Word documents in one call, one per item (\"each summary in its own document\"): documents is "
    "a list of {title, paragraphs}; each is saved as its title in the user's save place and read back.",
    {"type": "object", "properties": {
        "documents": {"type": "array", "minItems": 1, "maxItems": MANY_MAX,
                      "items": {"type": "object", "properties": {
                          "title": {"type": "string", "maxLength": 300}, "paragraphs": _PARAS,
                          "text": {"type": "string", "description": "Plain text; each line becomes a paragraph."}},
                          "required": ["title"], "additionalProperties": False}},
        "folder": {"type": "string", "maxLength": 1024,
                   "description": "Only a folder the user named; Voxling otherwise puts them where the user wants."},
        "again": {"type": "boolean", "description": "true only when the user asks to make them again as new files."},
    }, "required": ["documents"], "additionalProperties": False},
    _word_many, _describe_word_many, 600.0, _normalize_word_many)

_chain(
    ARTICLES_DOCS,
    "Top news stories to Word, one document each, in one call with count: lists them with web.links, opens them "
    "in tabs, reads them, summarises each and makes the documents. Only when the result asks: call again with "
    "documents.",
    {"type": "object", "properties": {
        "count": {"type": "integer", "minimum": 1, "maximum": ARTICLES_MAX, "description": "How many stories."},
        "documents": {"type": "array", "minItems": 1, "maxItems": MANY_MAX,
                      "items": {"type": "object", "properties": {
                          "title": {"type": "string", "maxLength": 300}, "paragraphs": _PARAS,
                          "text": {"type": "string", "description": "Plain text; each line becomes a paragraph."}},
                          "required": ["title"], "additionalProperties": False},
                      "description": "Only when a result asks for them: one summary per story read, in order."},
        "start": {"type": "integer", "minimum": 1, "description": "From this story on (1 = the first)."},
        "tab": {"type": "string", "maxLength": 200, "description": "An open tab's title or address. Default: the "
                                                                    "page in front."},
        "url": {"type": "string", "maxLength": 2048, "description": "Only a page address the user gave."},
        "open_tabs": {"type": "boolean", "description": "false: read them without opening tabs."},
        "folder": {"type": "string", "maxLength": 1024, "description": "Only a folder the user named."},
        "again": {"type": "boolean", "description": "true only when the user asks to make them again."},
        "language": _LANGUAGE,
        "only_read": {"type": "boolean", "description": "true when the user asked only to open or read them, "
                                                        "with no documents."},
        "urls": {"type": "array", "minItems": 1, "maxItems": ARTICLES_MAX, "items": {"type": "string", "maxLength": 2048},
                 "x-unlisted": True, "description": "Voxling's own: exactly these pages, the ones that are still missing."},
        "titles": {"type": "array", "maxItems": ARTICLES_MAX, "items": {"type": "string", "maxLength": 300}, "x-unlisted": True,
                   "description": "Voxling's own: the headlines of urls."},
    }, "additionalProperties": False},
    _articles_to_docs, _describe_articles, 600.0, _normalize_articles)

# The Word document's path is settled the way every new file is (``core.save_place``): the runner asks "where
# should I save it?" before the chain makes anything, and hands the chain the full path in the chosen folder.
save_place.SAVERS[EXCEL_WORD] = save_place.Saver("path", "document", ("docx", "pdf"),
                                                 when=lambda a: bool(a.get("path")))
