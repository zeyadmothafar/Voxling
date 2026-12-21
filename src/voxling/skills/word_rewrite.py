"""office.word_rewrite: new body text for existing Word documents, each keeping its title and basic formatting.

On 21 Dec Voxling made five Word documents of article summaries; then "the summaries are too short, make them more
detailed" had no skill: files.read refused .docx ("not a text file") and office.word_replace changes short words
only. Now the caller reads the documents (office.word_read with paths), writes the new text itself (the job worker
does; this skill never writes text with a model) and passes it here, for one document or many in one call:

* the whole body (everything after the title), one section (the paragraphs under a heading) or one paragraph;
* the title stays as it is; new paragraphs take the style, font, size, colour and alignment of the body text they
  replace (a paragraph given with its own style, such as "Heading 2" or "List Bullet", takes that style);
* a document open in Word is changed there and saved; one that is not is opened hidden, changed, saved and closed.
  One with changes the user has not saved is left alone (saving would save their edits too);
* each document is read back after saving (the title, the new paragraphs and what follows them), and a copy from
  before is kept so "Undo that" puts it back (``undo.office_restore``);
* only documents this conversation made or the user's request names are changed without asking
  (``files.scope_risk``); any other needs the user's yes.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from voxling.core.text import N_, fmt

from . import office
from .base import Risk, SkillContext, SkillResult
from .office import ComLayer, OfficeError

log = logging.getLogger("voxling.skills.word_rewrite")

NAME = "office.word_rewrite"
MAX_DOCS = 20
TYPES = ("docx", "docm", "doc", "rtf")
_TITLE_STYLE = -63  # wdStyleTitle
_BODY_LEVEL = 10  # wdOutlineLevelBodyText


def _clean(text: Any) -> str:
    return " ".join(str(text or "").replace("\r", " ").replace("\x07", " ").replace("\x0b", " ").split())


# --------------------------------------------------------------------------- the arguments


def entries(args: dict[str, Any]) -> list[dict[str, Any]]:
    """The documents to rewrite: ``[{path, paras, section, paragraph}]`` (raises ``OfficeError``)."""
    docs = args.get("documents")
    if not isinstance(docs, list) or not docs:
        raise OfficeError(N_("Give the documents to rewrite, each with its path and its new text."))
    if len(docs) > MAX_DOCS:
        raise OfficeError(fmt("At most {n} documents can be rewritten at once.", n=MAX_DOCS))
    out = []
    for doc in docs:
        if not isinstance(doc, dict) or not str(doc.get("path") or "").strip():
            raise OfficeError(N_("Each document to rewrite needs its path."))
        paras = office._paragraphs({"text": doc.get("text"), "paragraphs": doc.get("paragraphs")})
        while paras and not paras[0][1].strip():
            paras.pop(0)
        while paras and not paras[-1][1].strip():
            paras.pop()
        if not paras:
            raise OfficeError(N_("Give the text to write."))
        section = " ".join(str(doc.get("section") or "").split())
        paragraph = doc.get("paragraph")
        if section and paragraph:
            raise OfficeError(N_("Give a section or a paragraph number, not both."))
        if paragraph is not None and (not isinstance(paragraph, int) or isinstance(paragraph, bool) or paragraph < 1):
            raise OfficeError(N_("The paragraph number counts from 1."))
        out.append({"path": str(doc["path"]).strip(), "paras": paras, "section": section, "paragraph": paragraph})
    return out


# --------------------------------------------------------------------------- the document (on Office's COM thread)


def _style_name(style: Any) -> str:
    try:
        return str(getattr(style, "NameLocal", style) or "")
    except Exception:  # noqa: BLE001
        return ""


def read_paragraphs(doc: Any) -> list[dict[str, Any]]:
    """Every paragraph: its text, where it is, its outline level (1-9 a heading, 10 body text) and whether it is
    styled as the title or bold throughout."""
    try:
        title = _style_name(doc.Styles.Item(_TITLE_STYLE))
    except Exception:  # noqa: BLE001
        title = ""
    out = []
    for p in doc.Paragraphs:
        rng = p.Range
        try:
            level = int(p.OutlineLevel)
        except Exception:  # noqa: BLE001
            level = _BODY_LEVEL
        style = _style_name(p.Style)
        try:
            bold = int(rng.Bold) in (-1, 1)
        except Exception:  # noqa: BLE001 - wdUndefined (mixed) or no answer
            bold = False
        out.append({"text": _clean(rng.Text), "start": int(rng.Start), "end": int(rng.End), "level": level,
                    "title": bool(title) and style == title, "bold": bold})
    return out


def title_index(paras: list[dict[str, Any]]) -> int | None:
    """The title: the first paragraph with text, when it is styled as the title or a heading, or bold throughout."""
    for i, p in enumerate(paras):
        if p["text"]:
            return i if p["title"] or p["level"] < _BODY_LEVEL or p["bold"] else None
    return None


def region(paras: list[dict[str, Any]], section: str, number: int | None, name: str) -> tuple[int, int, int]:
    """``(first, last, after)``: the paragraphs to replace (``last < first``: none; then the new ones go after
    paragraph ``after``)."""
    top = title_index(paras)
    begin = 0 if top is None else top + 1
    if section:
        want = section.casefold()
        heads = [i for i, p in enumerate(paras) if p["text"] and (p["level"] < _BODY_LEVEL or p["title"])]
        match = ([i for i in heads if paras[i]["text"].casefold() == want]
                 or [i for i in heads if want in paras[i]["text"].casefold()])
        if not match:
            listed = ", ".join(repr(paras[i]["text"][:40]) for i in heads[:8]) or "none"
            raise OfficeError(fmt('{name} has no heading "{section}" (its headings: {headings}).', name=name,
                                  section=section, headings=listed))
        h = match[0]
        level = paras[h]["level"] if paras[h]["level"] < _BODY_LEVEL else 0
        end = next((k for k in range(h + 1, len(paras)) if paras[k]["level"] <= level
                    or (level == 0 and paras[k]["title"])), len(paras))
        return h + 1, end - 1, h
    if number is not None:
        body = [i for i in range(begin, len(paras)) if paras[i]["text"] and paras[i]["level"] >= _BODY_LEVEL]
        if number > len(body):
            raise OfficeError(fmt("{name} has {n} paragraphs of body text, so there is no paragraph {number}.",
                                  name=name, n=len(body), number=number))
        i = body[number - 1]
        return i, i, i - 1
    return begin, len(paras) - 1, begin - 1


def _sample(doc: Any, paras: list[dict[str, Any]], first: int, last: int) -> dict[str, Any] | None:
    """The look of the body text being replaced: its first paragraph of body text."""
    for i in range(first, last + 1):
        if paras[i]["text"] and paras[i]["level"] >= _BODY_LEVEL and not paras[i]["title"]:
            p = doc.Paragraphs.Item(i + 1)
            font = p.Range.Font
            look: dict[str, Any] = {"style": _style_name(p.Style) or -1}
            for key in ("Name", "Size", "Color", "Bold", "Italic"):
                try:
                    look[key] = getattr(font, key)
                except Exception:  # noqa: BLE001
                    continue
            try:
                look["Alignment"] = p.Alignment
            except Exception:  # noqa: BLE001
                pass
            return look
    return None


def _apply(p: Any, look: dict[str, Any] | None) -> None:
    if look is None:
        p.Style = -1  # Normal: new text after a heading never inherits it
        return
    p.Style = look["style"]
    font = p.Range.Font
    for key in ("Name", "Size", "Color", "Bold", "Italic"):
        if key in look and look[key] not in (None, 9999999):  # wdUndefined: mixed in the old text, left alone
            try:
                setattr(font, key, look[key])
            except Exception:  # noqa: BLE001
                continue
    if look.get("Alignment") not in (None, 9999999):
        try:
            p.Alignment = look["Alignment"]
        except Exception:  # noqa: BLE001
            pass


def replace(doc: Any, entry: dict[str, Any], name: str) -> dict[str, Any]:
    """Put the new paragraphs in place; returns what the read-back checks."""
    before = read_paragraphs(doc)
    first, last, after = region(before, entry["section"], entry["paragraph"], name)
    texts = [t for _style, t in entry["paras"]]
    joined = "\r".join(texts)
    look = _sample(doc, before, first, last) if last >= first else None
    if last >= first:
        start = before[first]["start"]
        for table in doc.Tables:
            if int(table.Range.Start) < before[last]["end"] and int(table.Range.End) > start:
                raise OfficeError(fmt("{name} has a table in the text to replace, which Voxling does not rewrite. "
                                      "Rewrite a section or a paragraph instead.", name=name))
        doc.Range(start, before[last]["end"] - 1).Text = joined  # the last paragraph mark (its format) stays
        at = first
    elif after >= 0:
        doc.Range(before[after]["end"] - 1, before[after]["end"] - 1).InsertAfter("\r" + joined)
        at = after + 1
    else:  # an empty document
        doc.Range(0, 0).InsertBefore(joined)
        at = 0
    for i, (style, _text) in enumerate(entry["paras"]):
        p = doc.Paragraphs.Item(at + i + 1)
        if style is not None and style != -1:
            try:
                p.Style = style
                continue
            except Exception:  # noqa: BLE001 - an unknown style name: the body's look
                log.debug("a Word style was not found")
        _apply(p, look)
    rtl = office._rtl_paragraphs(texts)
    if any(rtl):
        for i, r in enumerate(rtl):
            try:
                doc.Paragraphs.Item(at + i + 1).ReadingOrder = office._WD_READING_RTL if r else office._WD_READING_LTR
            except Exception:  # noqa: BLE001
                continue
    kept = [p["text"] for p in before[:at]]
    rest = [p["text"] for p in before[last + 1:]] if last >= first else [p["text"] for p in before[at:]]
    top = title_index(before)
    return {"at": at, "new": [_clean(t) for t in texts], "kept": kept, "rest": rest,
            "title": before[top]["text"] if top is not None and top < at else "",
            "replaced": max(0, last - first + 1)}


def check(doc: Any, plan: dict[str, Any]) -> tuple[bool, str]:
    """The document reads as planned: what came before (the title) unchanged, the new paragraphs, then the rest."""
    now = [p["text"] for p in read_paragraphs(doc)]
    at, new = plan["at"], plan["new"]
    ok = (now[:at] == plan["kept"] and now[at:at + len(new)] == new and now[at + len(new):] == plan["rest"])
    title = f"its title {office._excerpt(plan['title'])!r} is kept; " if plan["title"] else ""
    seen = (f"{doc.Name}: {title}{len(new)} new paragraph{'s' if len(new) != 1 else ''} from "
            f"{office._excerpt(new[0])!r} to {office._excerpt(new[-1])!r}")
    if not ok:
        seen += "; but the document reads differently afterwards"
    return ok, seen


def rewrite_one(com: ComLayer, path: Path, entry: dict[str, Any], snapshot: Path | None) -> dict[str, Any]:
    """Rewrite one document, save it and read it back (on Office's COM thread)."""
    app = com.active(office.WORD)
    started = app is None
    if started:
        app = com.create(office.WORD)  # stays hidden: nothing here makes it visible
    office._ready(com, app, "Word")
    doc = next((d for d in app.Documents if office._same_file(str(d.FullName), path)), None)
    opened_here = doc is None
    try:
        if opened_here:
            alerts = app.DisplayAlerts
            app.DisplayAlerts = office._WD_ALERTS_NONE
            previous = app.AutomationSecurity
            app.AutomationSecurity = office._MSO_FORCE_DISABLE
            try:
                # FileName, ConfirmConversions, ReadOnly, AddToRecentFiles, PasswordDocument, PasswordTemplate, Revert,
                # WritePasswordDocument, WritePasswordTemplate, Format, Encoding, Visible (hidden)
                doc = app.Documents.Open(str(path), False, False, False, "", "", False, "", "", 0, com.missing,
                                         False)
            finally:
                app.AutomationSecurity = previous
                app.DisplayAlerts = alerts
        elif not bool(doc.Saved):
            raise OfficeError(fmt("{name} is open in Word with changes that are not saved, so Voxling left it as it "
                                  "is. Save or close it, then ask again.", name=path.name))
        if bool(doc.ReadOnly):
            raise OfficeError(fmt("{name} is open read-only, so it cannot be changed.", name=path.name))
        if snapshot is not None:
            shutil.copy2(path, snapshot)  # the saved file is the document: the copy for "Undo that"
        plan = replace(doc, entry, path.name)
        since = time.time()
        doc.Save()
        ok, seen = office._look(NAME, lambda: check(doc, plan))
        written, where = office._file_written(path, since)
        return {"path": str(path), "document": str(doc.Name), "paragraphs": len(plan["new"]),
                "replaced": plan["replaced"], "title_kept": bool(plan["title"]), "open": not opened_here,
                "verified": bool(ok) and written, "seen": f"{seen}; {where}"}
    finally:
        if opened_here and doc is not None:
            try:
                doc.Close(office._WD_DO_NOT_SAVE)  # saved above; nothing more to keep
            except Exception:  # noqa: BLE001
                log.info("%s: a document opened for the rewrite did not close", NAME)
        if started and not com.private:
            office._quit_unused(app, office.WORD)


# --------------------------------------------------------------------------- the skill


async def _rewrite(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    from .undo import step, undo_dir

    items = entries(args)
    paths = []
    for item in items:
        p = await asyncio.to_thread(office._source_file, item["path"], ctx, TYPES, "Word")
        if any(os.path.normcase(str(p)) == os.path.normcase(str(q)) for q in paths):
            raise OfficeError(fmt("{name} is listed twice.", name=p.name))
        paths.append(p)
    done: list[dict[str, Any]] = []
    failed: list[str] = []
    undo: list[dict[str, Any]] = []
    for item, path in zip(items, paths):
        try:
            snapshot = undo_dir() / f"{os.urandom(8).hex()}{path.suffix.lower()}"
        except OSError:
            snapshot = None
        try:
            out = await office._job("Word", lambda com, p=path, e=item, s=snapshot: rewrite_one(com, p, e, s),
                                    office.FILE_TIMEOUT_S)
        except OfficeError as exc:
            failed.append(f"{path.name}: {exc.message}")
            if snapshot is not None and snapshot.exists():
                snapshot.unlink(missing_ok=True)
            continue
        done.append(out)
        if snapshot is not None and snapshot.is_file():
            undo.append(step("undo.office_restore", app="Word", path=str(path), snapshot=str(snapshot)))
    log.info("%s: %d of %d document(s) rewritten", NAME, len(done), len(items))
    verified: bool | None = all(d["verified"] for d in done) if done else None
    seen = "; ".join(d.pop("seen") for d in done)
    for d in done:
        d.pop("verified")
    data: dict[str, Any] = {"documents": done, "rewritten": len(done)}
    names = ", ".join(d["document"] for d in done)
    if failed:
        data["failed"] = failed
        summary = (f"Rewrote {len(done)} of {len(items)} documents ({names or 'none'}); not changed: "
                   + "; ".join(failed) + ". Tell the user which were not changed and why.")
        return SkillResult(False, summary, data, error=failed[0], verified=verified if done else None, seen=seen,
                           undo=undo or None)
    what = ("the section" if items[0]["section"] else "the paragraph") if len(items) == 1 and (
        items[0]["section"] or items[0]["paragraph"]) else "the body"
    summary = (f"Rewrote {what} of {len(done)} Word document{'s' if len(done) != 1 else ''} ({names}), kept each "
               "title and the body's formatting, and saved them.")
    if verified is False:
        summary += " Reading them back shows something else: tell the user it is not right yet."
    return SkillResult(True, summary, data, verified=verified, seen=seen, undo=undo or None)


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    from .files import scope_risk

    docs = args.get("documents") if isinstance(args.get("documents"), list) else []
    raws = [d.get("path") for d in docs if isinstance(d, dict)]
    denied = office._source_risk(raws, ctx)
    if denied.level != "safe":
        return denied
    return scope_risk(raws, ctx, "change") or office.SAFE


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any]:
    """Each document's path found once, off the event loop, so the risk check and the run see the same files."""
    docs = args.get("documents")
    if not isinstance(docs, list):
        return args

    def work() -> dict[str, Any]:
        return {**args, "documents": [{**d, "path": office._found(d.get("path"), ctx)} if isinstance(d, dict) else d
                                      for d in docs]}

    return await asyncio.to_thread(work)


def _describe(args: dict[str, Any]) -> str:
    docs = [d for d in (args.get("documents") or []) if isinstance(d, dict)]
    names = ", ".join(Path(str(d.get("path") or "")).name for d in docs[:3]) + (
        f" and {len(docs) - 3} more" if len(docs) > 3 else "")
    return f"Rewrite the text of {len(docs)} Word document{'s' if len(docs) != 1 else ''}: {names}."


office._add(
    NAME,
    "Replace the body text of existing Word documents (all of it, one section or one paragraph) with new text you "
    "wrote, keeping each title and the formatting; many documents in one call; saved and read back. Read them "
    "first with office.word_read (paths).",
    {"type": "object", "properties": {
        "documents": {"type": "array", "minItems": 1, "maxItems": MAX_DOCS, "items": {
            "type": "object", "properties": {
                "path": {"type": "string", "description": "The document, e.g. Desktop\\Summary 1.docx."},
                "text": {"type": "string", "maxLength": office.MAX_DOC_CHARS,
                         "description": "The new text, one paragraph per line (the title is kept, not repeated)."},
                "paragraphs": {"type": "array", "items": {"type": "object", "properties": {
                    "style": {"type": "string"}, "text": {"type": "string"}}},
                    "description": "Instead of text: paragraphs with their own style "
                                   "(\"Heading 2\", \"List Bullet\")."},
                "section": {"type": "string", "maxLength": 200,
                            "description": "Only the paragraphs under this heading."},
                "paragraph": {"type": "integer", "minimum": 1,
                              "description": "Only this paragraph of the body text (1 = the first after the title)."}},
            "required": ["path"]}}},
     "required": ["documents"]},
    _rewrite, _describe, _risk, _prepare,
)
