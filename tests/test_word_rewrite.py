"""Rewriting existing Word documents, and reading documents the request named (21 Dec).

After making five Word documents of article summaries, "the summaries are too short, make them more detailed" had
no skill: files.read refused .docx ("not a text file") and office.word_replace changes short words only. Now
office.word_read reads several documents in one call, office.word_rewrite replaces their bodies (all of it, a
section or a paragraph) keeping each title and the body's look, and files.read hands .docx, .xlsx and .pptx to the
document readers. A document skill touches without asking only files this conversation made or the request names.

Most tests run on a fake Word that keeps paragraphs with their marks the way Word does (the text after a replaced
range keeps the last paragraph's mark and format). The real test starts its own hidden Word through
``RealCom(private=True)`` (never the user's) and writes only under ``tmp_path``.
"""
from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_skill_summaries import make_xlsx
from tests.test_skills_office import _deck, _gone, _installed, make_docx
from voxling.skills import files, office, undo, word_rewrite
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import CATALOGUE_BUDGET, check_args, catalogue

load_all()

STYLES = {-1: "Normal", -2: "Heading 1", -3: "Heading 2", -63: "Title", -49: "List Bullet"}
LEVELS = {"Heading 1": 1, "Heading 2": 2}


def para(text: str, style: str = "Normal", font: str = "Calibri", size: float = 11.0, color: int = 0,
         bold: bool = False, align: int = 0) -> dict[str, Any]:
    return {"text": text, "style": style, "bold": bold, "align": align, "order": 1,
            "font": {"Name": font, "Size": size, "Color": color, "Bold": -1 if bold else 0, "Italic": 0}}


class _Font:
    def __init__(self, p: dict[str, Any]) -> None:
        object.__setattr__(self, "_p", p)

    def __getattr__(self, key: str) -> Any:
        return self._p["font"][key]

    def __setattr__(self, key: str, value: Any) -> None:
        self._p["font"][key] = value


class _Range:
    def __init__(self, doc: "Doc", start: int, end: int) -> None:
        self.doc, self.Start, self.End = doc, start, end

    @property
    def Text(self) -> str:
        return self.doc.full()[self.Start:self.End]

    @Text.setter
    def Text(self, value: str) -> None:
        self.doc.splice(self.Start, self.End, value)

    def InsertAfter(self, text: str) -> None:
        self.doc.splice(self.End, self.End, text)

    def InsertBefore(self, text: str) -> None:
        self.doc.splice(self.Start, self.Start, text)

    @property
    def Bold(self) -> int:
        return -1 if self.doc.paras[self.doc.at(self.Start)]["bold"] else 0

    @property
    def Font(self) -> _Font:
        return _Font(self.doc.paras[self.doc.at(self.Start)])


class _Para:
    def __init__(self, doc: "Doc", i: int) -> None:
        self.doc, self.i = doc, i

    @property
    def p(self) -> dict[str, Any]:
        return self.doc.paras[self.i]

    @property
    def Range(self) -> _Range:
        start = self.doc.start(self.i)
        return _Range(self.doc, start, start + len(self.p["text"]) + 1)

    @property
    def OutlineLevel(self) -> int:
        return LEVELS.get(self.p["style"], 10)

    @property
    def Style(self) -> Any:
        return SimpleNamespace(NameLocal=self.p["style"])

    @Style.setter
    def Style(self, value: Any) -> None:
        self.p["style"] = STYLES.get(value, value) if isinstance(value, int) else str(value)

    @property
    def Alignment(self) -> int:
        return self.p["align"]

    @Alignment.setter
    def Alignment(self, value: int) -> None:
        self.p["align"] = value

    @property
    def ReadingOrder(self) -> int:
        return self.p["order"]

    @ReadingOrder.setter
    def ReadingOrder(self, value: int) -> None:
        self.p["order"] = value


class _Paras:
    def __init__(self, doc: "Doc") -> None:
        self.doc = doc

    @property
    def Count(self) -> int:
        return len(self.doc.paras)

    def Item(self, i: int) -> _Para:
        return _Para(self.doc, i - 1)

    def __iter__(self):
        return iter([_Para(self.doc, i) for i in range(len(self.doc.paras))])


class Doc:
    """A Word document: paragraphs, each with its mark's format; a replaced range ends on the last mark."""

    def __init__(self, app: "Word", path: Path, paras: list[dict[str, Any]]) -> None:
        self.app, self.path, self.paras = app, path, paras
        self.Saved, self.ReadOnly, self.saves, self.closed = True, False, 0, False
        self.Styles = SimpleNamespace(Item=lambda n: SimpleNamespace(NameLocal=STYLES[n]))
        self.Tables: list[Any] = []

    Name = property(lambda self: self.path.name)
    FullName = property(lambda self: str(self.path))
    Paragraphs = property(lambda self: _Paras(self))

    def full(self) -> str:
        return "".join(p["text"] + "\r" for p in self.paras)

    def start(self, i: int) -> int:
        return sum(len(p["text"]) + 1 for p in self.paras[:i])

    def at(self, pos: int) -> int:
        for i in range(len(self.paras)):
            if pos < self.start(i) + len(self.paras[i]["text"]) + 1:
                return i
        return len(self.paras) - 1

    def splice(self, s: int, e: int, text: str) -> None:
        a, b = self.at(s), self.at(max(s, e - 1) if e > s else s)
        full = self.full()
        parts = (full[:s] + text + full[e:]).split("\r")[:-1]
        attrs = self.paras[:a] + [copy.deepcopy(self.paras[a]) for _ in range(text.count("\r"))] + self.paras[b:]
        assert len(attrs) == len(parts), (len(attrs), len(parts))
        for p, t in zip(attrs, parts):
            p["text"] = t
        self.paras = attrs
        self.Saved = False

    def Range(self, s: int, e: int) -> _Range:
        return _Range(self, s, e)

    def Save(self) -> None:
        self.saves += 1
        self.Saved = True
        self.app.disk[str(self.path)] = copy.deepcopy(self.paras)
        self.path.write_text("\n".join(p["text"] for p in self.paras), encoding="utf-8")  # a fresh file time

    def Close(self, how: int = 0) -> None:
        self.closed = True
        self.app.docs.remove(self)


class _Docs:
    def __init__(self, app: "Word") -> None:
        self.app = app

    def __iter__(self):
        return iter(list(self.app.docs))

    def Open(self, path: str, *rest: Any) -> Doc:
        assert rest[1] is False, "never read-only: it is saved"
        assert rest[-1] is False, "opened hidden"
        doc = Doc(self.app, Path(path), copy.deepcopy(self.app.disk[path]))
        self.app.docs.append(doc)
        self.app.opened.append(path)
        return doc


class Word:
    Name = "Microsoft Word"

    def __init__(self) -> None:
        self.docs: list[Doc] = []
        self.disk: dict[str, list[dict[str, Any]]] = {}  # documents saved on disk, by path
        self.opened: list[str] = []
        self.DisplayAlerts, self.AutomationSecurity, self.Visible = -1, 1, False

    Documents = property(lambda self: _Docs(self))

    def file(self, path: Path, paras: list[dict[str, Any]], open_: bool = False) -> Path:
        self.disk[str(path)] = copy.deepcopy(paras)
        path.write_text("\n".join(p["text"] for p in paras), encoding="utf-8")
        if open_:
            self.docs.append(Doc(self, path, copy.deepcopy(paras)))
        return path


class Com(office.ComLayer):
    def __init__(self, word: Word) -> None:
        self.word = word

    def call(self, fn, timeout):
        return fn()

    def active(self, progid):
        return self.word if progid == office.WORD else None

    def create(self, progid):
        raise AssertionError("Word is running: no second one")


@pytest.fixture
def word(monkeypatch, tmp_path):
    w = Word()
    previous = office.use_com_layer(Com(w))
    (tmp_path / "undo").mkdir()
    monkeypatch.setattr(undo, "undo_dir", lambda: tmp_path / "undo")
    yield w
    office.use_com_layer(previous)


def summary_doc(n: int) -> list[dict[str, Any]]:
    return [para(f"Article {n}", "Title", font="Calibri Light", size=28.0),
            para(f"Short summary {n}.", font="Georgia", size=12.0, color=0x333333, align=3)]


def ctx_for(tmp_path: Path, made: tuple[str, ...] = (), request: str = "") -> SkillContext:
    return SkillContext(settings=None, home=tmp_path, made=made, request=request)


def run(name: str, ctx: SkillContext, **args: Any):
    skill = REGISTRY[name]
    checked, error = check_args(skill.params, args)
    assert not error, error
    checked = asyncio.run(skill.prepare_fn(checked, ctx)) if skill.prepare_fn else checked
    return asyncio.run(skill.run(checked, ctx))


def texts(doc_paras: list[dict[str, Any]]) -> list[str]:
    return [p["text"] for p in doc_paras]


# =========================================================================== rewriting


def test_one_document_gets_a_longer_body_with_its_title_and_look_kept(word, tmp_path):
    path = word.file(tmp_path / "Summary 1.docx", summary_doc(1), open_=True)
    ctx = ctx_for(tmp_path, made=(str(path),))
    assert REGISTRY[word_rewrite.NAME].risk({"documents": [{"path": str(path), "text": "x"}]}, ctx).level == "safe"
    new = "The first detailed paragraph.\nA second paragraph with more facts.\nA closing line."
    r = run(word_rewrite.NAME, ctx, documents=[{"path": str(path), "text": new}])
    assert r.ok and r.verified is True, r.summary
    saved = word.disk[str(path)]
    assert texts(saved) == ["Article 1", "The first detailed paragraph.", "A second paragraph with more facts.",
                            "A closing line."]
    assert saved[0]["style"] == "Title" and saved[0]["font"]["Name"] == "Calibri Light"  # the title as it was
    for p in saved[1:]:  # each new paragraph looks like the body it replaced
        assert p["style"] == "Normal" and p["font"]["Name"] == "Georgia" and p["font"]["Size"] == 12.0
        assert p["font"]["Color"] == 0x333333 and p["align"] == 3
    assert r.data["documents"][0]["title_kept"] is True and r.data["documents"][0]["open"] is True
    assert "its title 'Article 1' is kept" in r.seen and "written just now" in r.seen
    assert not word.opened  # it was open: changed there, never opened a second time
    step, = r.undo
    assert step["skill"] == "undo.office_restore" and step["args"]["path"] == str(path)
    assert Path(step["args"]["snapshot"]).read_text(encoding="utf-8") == "Article 1\nShort summary 1."


def test_five_documents_in_one_call_the_closed_ones_opened_hidden_and_closed(word, tmp_path):
    paths = [word.file(tmp_path / f"Summary {n}.docx", summary_doc(n), open_=n <= 2) for n in range(1, 6)]
    ctx = ctx_for(tmp_path, made=tuple(str(p) for p in paths))
    docs = [{"path": str(p), "text": f"Detailed summary {n}, first part.\nDetailed summary {n}, second part."}
            for n, p in enumerate(paths, 1)]
    r = run(word_rewrite.NAME, ctx, documents=docs)
    assert r.ok and r.verified is True and r.data["rewritten"] == 5, r.summary
    for n, p in enumerate(paths, 1):
        assert texts(word.disk[str(p)]) == [f"Article {n}", f"Detailed summary {n}, first part.",
                                            f"Detailed summary {n}, second part."]
    assert word.opened == [str(p) for p in paths[2:]]  # the three that were closed, hidden
    assert [d.Name for d in word.docs] == ["Summary 1.docx", "Summary 2.docx"]  # and closed again
    assert len(r.undo) == 5 and "Rewrote the body of 5 Word documents" in r.summary
    assert REGISTRY[word_rewrite.NAME].describe({"documents": docs}).startswith("Rewrite the text of 5 Word documents")


def test_a_section_or_one_paragraph_only(word, tmp_path):
    body = [para("Report", "Title"), para("Intro", "Heading 1"), para("Old intro."), para("Results", "Heading 1"),
            para("Old result one."), para("Old result two."), para("Next steps", "Heading 1"), para("Keep this.")]
    path = word.file(tmp_path / "Report.docx", body)
    ctx = ctx_for(tmp_path, request="make the results section of report.docx longer")
    r = run(word_rewrite.NAME, ctx, documents=[{"path": str(path), "section": "results",
                                                "text": "New result A.\nNew result B.\nNew result C."}])
    assert r.ok and r.verified is True, r.summary
    assert texts(word.disk[str(path)]) == ["Report", "Intro", "Old intro.", "Results", "New result A.",
                                           "New result B.", "New result C.", "Next steps", "Keep this."]
    assert word.disk[str(path)][4]["style"] == "Normal"
    r = run(word_rewrite.NAME, ctx, documents=[{"path": str(path), "paragraph": 1, "text": "A new intro."}])
    assert r.ok and texts(word.disk[str(path)])[2] == "A new intro." and "the paragraph" in r.summary
    r = run(word_rewrite.NAME, ctx, documents=[{"path": str(path), "section": "Budget", "text": "x"}])
    assert not r.ok and "has no heading \"Budget\"" in r.summary and "'Results'" in r.summary
    r = run(word_rewrite.NAME, ctx, documents=[{"path": str(path), "paragraph": 9, "text": "x"}])
    assert not r.ok and "no paragraph 9" in r.summary


def test_new_paragraphs_may_carry_their_own_styles(word, tmp_path):
    path = word.file(tmp_path / "Notes.docx", summary_doc(1), open_=True)
    r = run(word_rewrite.NAME, ctx_for(tmp_path, made=(str(path),)), documents=[{"path": str(path), "paragraphs": [
        {"style": "Heading 2", "text": "Background"}, {"text": "Longer text."},
        {"style": "List Bullet", "text": "A point"}]}])
    assert r.ok and r.verified is True
    assert [p["style"] for p in word.disk[str(path)]] == ["Title", "Heading 2", "Normal", "List Bullet"]


def test_unsaved_changes_of_the_user_are_never_saved_for_them(word, tmp_path):
    a = word.file(tmp_path / "Summary 1.docx", summary_doc(1), open_=True)
    b = word.file(tmp_path / "Summary 2.docx", summary_doc(2), open_=True)
    word.docs[0].Saved = False  # the user is typing in it
    ctx = ctx_for(tmp_path, made=(str(a), str(b)))
    r = run(word_rewrite.NAME, ctx, documents=[{"path": str(a), "text": "New 1."}, {"path": str(b), "text": "New 2."}])
    assert not r.ok and r.data["rewritten"] == 1 and "Rewrote 1 of 2 documents" in r.summary
    assert "changes that are not saved" in r.data["failed"][0] and word.docs[0].saves == 0
    assert texts(word.disk[str(b)]) == ["Article 2", "New 2."] and len(r.undo) == 1


def test_wrong_arguments_change_nothing(word, tmp_path):
    path = word.file(tmp_path / "Summary 1.docx", summary_doc(1))
    ctx = ctx_for(tmp_path, made=(str(path),))
    for docs, said in (([{"path": str(path)}], "Give the text to write"),
                       ([{"path": str(path), "text": "x", "section": "A", "paragraph": 1}], "not both"),
                       ([{"path": str(path), "text": "x"}, {"path": str(path), "text": "y"}], "listed twice"),
                       ([{"path": str(tmp_path / "missing.docx"), "text": "x"}], "There is no file")):
        r = run(word_rewrite.NAME, ctx, documents=docs)
        assert not r.ok and said in r.summary, r.summary
    assert texts(word.disk[str(path)]) == ["Article 1", "Short summary 1."] and not word.opened


# =========================================================================== reading several, and files.read


def test_word_read_reads_several_documents_in_one_call(tmp_path, monkeypatch):
    monkeypatch.setattr(office, "_app_running", lambda progid: False)
    a, b = make_docx(tmp_path / "Report A.docx"), make_docx(tmp_path / "Report B.docx")
    ctx = ctx_for(tmp_path, made=(str(a), str(b)))
    r = run("office.word_read", ctx, paths=[str(a), str(b)])
    assert r.ok and [d["document"] for d in r.data["documents"]] == ["Report A.docx", "Report B.docx"]
    assert r.data["documents"][0]["blocks"][0] == {"n": 1, "heading": 0, "text": "Quarterly report"}
    assert REGISTRY["office.word_read"].describe({"paths": [str(a), str(b)]}) == \
        "Read the text of 2 Word documents: Report A.docx, Report B.docx."
    r = run("office.word_read", ctx, paths=[str(a), str(tmp_path / "gone.docx")])
    assert r.ok and len(r.data["documents"]) == 1 and "gone.docx" in r.data["failed"][0]


@pytest.mark.parametrize("make,kind,expect", [
    (lambda p: make_docx(p / "Plan.docx"), "Word document", "Quarterly report\nIntro\nPlain text here."),
    (lambda p: make_xlsx(p / "Plan.xlsx"), "Excel workbook", "Sheet: "),
    (lambda p: _deck(p, "Plan.pptx"), "PowerPoint presentation", "Slide 1: Plan 2025"),
])
def test_files_read_hands_office_documents_to_their_readers(tmp_path, make, kind, expect):
    (tmp_path / "Documents").mkdir(exist_ok=True)
    path = make(tmp_path)
    ctx = ctx_for(tmp_path, request=f"read {path.name}")
    assert REGISTRY["files.read"].risk({"path": str(path)}, ctx).level == "safe"
    r = run("files.read", ctx, path=str(path))
    assert r.ok and r.data["kind"] == kind and expect in r.data["text"], r.summary
    assert REGISTRY["files.read"].describe({"path": str(path)}) == f"Read the text of {path}."


# =========================================================================== the scope guard


def test_documents_outside_the_request_and_this_conversation_need_a_yes(tmp_path):
    private = tmp_path / "Desktop" / "Family"
    private.mkdir(parents=True)
    letter = make_docx(private / "Letter.docx")
    made = make_docx(tmp_path / "Desktop" / "Summary 1.docx")
    rewrite = REGISTRY[word_rewrite.NAME]
    asked = "the summaries are too short, edit all of the word documents and make them more detailed"
    ctx = ctx_for(tmp_path, made=(str(made),), request=asked)
    # 21 Dec: files in a private folder on the Desktop, never named
    for skill, args in ((rewrite, {"documents": [{"path": str(made), "text": "x"}, {"path": str(letter), "text": "x"}]}),
                        (REGISTRY["office.word_read"], {"paths": [str(made), str(letter)]}),
                        (REGISTRY["files.read"], {"path": str(letter)})):
        risk = skill.risk(args, ctx)
        assert risk.level == "confirm" and risk.kind == "privacy" and "Letter.docx" in risk.reason, risk
    assert rewrite.risk({"documents": [{"path": str(made), "text": "x"}]}, ctx).level == "safe"
    # named by its name, or by its folder: no question
    for said in ("make letter.docx longer", "rewrite the letter in the family folder"):
        assert files.in_scope(letter, ctx_for(tmp_path, request=said))
    # a general folder is not a name; nor is an empty request
    assert not files.in_scope(letter, ctx_for(tmp_path, request="rewrite the documents on my desktop"))
    assert not files.in_scope(letter, ctx_for(tmp_path))
    assert files.in_scope(made, ctx_for(tmp_path, made=(str(made),)))


# =========================================================================== the catalogue


def test_the_catalogue_grew_by_exactly_the_new_line():
    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) == CATALOGUE_BUDGET  # exact
    line, = [l for l in text.splitlines() if l.startswith(word_rewrite.NAME + "(")]
    assert line.startswith("office.word_rewrite(documents): Replace the body text")
    assert len(line.encode()) + 1 == 60
    without = catalogue({k: v for k, v in registry.items() if k != word_rewrite.NAME},
                        budget=CATALOGUE_BUDGET - len(line.encode()) - 1)
    assert [l for l in text.splitlines() if l != line] == without.splitlines()
    assert "office.word_read(path?, document?, …)" in text  # its new paths argument changed nothing shown


# =========================================================================== real Word (a hidden instance of its own)


@pytest.fixture
def private_word(monkeypatch, tmp_path):
    layer = office.RealCom(private=True)
    previous = office.use_com_layer(layer)
    (tmp_path / "undo").mkdir()
    monkeypatch.setattr(undo, "undo_dir", lambda: tmp_path / "undo")
    yield layer
    layer.shutdown()
    office.use_com_layer(previous)
    for pid in layer.pids:
        assert _gone(pid), "a private Word was left running"


@pytest.mark.skipif(not _installed("Word.Application"), reason="real Office: Word is not installed")
def test_real_word_rewrites_one_and_five_documents(private_word, tmp_path):
    if office.process_running("WINWORD.EXE"):
        pytest.skip("Word is open; Windows would hand back the user's own Word")
    ctx = SkillContext(settings=None, home=tmp_path)
    paths = []
    for n in range(1, 6):
        path = tmp_path / f"Summary {n}.docx"
        r = run("office.word_new", ctx, path=str(path), title=f"Article {n}",
                paragraphs=[{"text": f"Short summary {n}."}])
        assert r.ok and r.verified is not False, r.summary
        paths.append(path)

    def close_all(com):  # the documents closed: the rewrite opens them hidden itself
        app = com.active(office.WORD)
        for d in list(app.Documents):
            d.Close(0)

    asyncio.run(office._job("Word", close_all))
    ctx = SkillContext(settings=None, home=tmp_path, made=tuple(str(p) for p in paths),
                       request="the summaries are too short, make them more detailed")
    one = "A detailed first paragraph about article 1.\nA second paragraph with the background."
    r = run(word_rewrite.NAME, ctx, documents=[{"path": str(paths[0]), "text": one}])
    assert r.ok and r.verified is True, (r.summary, r.seen)
    blocks = office.docx_blocks(paths[0])
    assert blocks == [{"heading": 0, "text": "Article 1"},
                      {"text": "A detailed first paragraph about article 1."},
                      {"text": "A second paragraph with the background."}]
    docs = [{"path": str(p), "text": f"Detailed summary {n}: first part.\nDetailed summary {n}: second part."}
            for n, p in enumerate(paths, 1)]
    r = run(word_rewrite.NAME, ctx, documents=docs)
    assert r.ok and r.verified is True and r.data["rewritten"] == 5, (r.summary, r.seen)
    for n, p in enumerate(paths, 1):
        assert office.docx_blocks(p) == [{"heading": 0, "text": f"Article {n}"},
                                         {"text": f"Detailed summary {n}: first part."},
                                         {"text": f"Detailed summary {n}: second part."}]
    r = run("files.read", ctx, path=str(paths[4]))
    assert r.ok and "Detailed summary 5: second part." in r.data["text"]

    def fonts(com):  # the body keeps the look of the body it replaced: the same font as Word's own body text
        app = com.active(office.WORD)
        doc = app.Documents.Open(str(paths[2]), False, True, False, "", "", False, "", "", 0, com.missing, False)
        try:
            return [(str(doc.Paragraphs.Item(i).Range.Font.Name), int(doc.Paragraphs.Item(i).OutlineLevel))
                    for i in (1, 2, 3)]
        finally:
            doc.Close(0)

    title, first, second = asyncio.run(office._job("Word", fonts))
    assert first == second and first[1] == 10 and title[0] != "" and title[1] == 10
