"""Documents a request only uses are not documents to make (23 Dec 2026, 22:07).

Voxling had made six Word documents from six articles. "Okay, now I want you to create a new Gmail email. Put summary for those
documents and attach them to the email." drafted the email with the six files attached, and the end check said that something was
missing: it had counted the live model's words for the job ("attach all six Word documents") as six documents to make. The worker
was sent back, and the next request, which joined the job, ended as incomplete as well.

* What a request reads, attaches, sends, opens, moves or translates is there already; "make six documents and attach them" is still
  six to make (English, Arabic, Spanish, French, Dutch).
* The user's own words come first: where they speak of documents that are there, the job's text cannot ask for new ones.
* Files attached to a draft, or changed, count as there, and Voxling never makes documents by itself for such a request.
* The line in the log names what is missing, by kind and number only.

All fakes: a scripted worker, stand-in skills, no Office, no browser, no Google.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest

from tests import test_live_session as live
from tests.test_asked import _hand, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import TOOL_SPECS, ScriptModel, _skill, call as fcall
from voxling.brain.live import job_worker
from voxling.skills import counted, end_state
from voxling.skills.base import FunctionSkill, SkillResult
from voxling.skills.counted import EACH, items_asked, spread
from voxling.skills.end_state import Step

MAIL = ("Okay, now I want you to create a new Gmail email. Put summary for those documents and attach them to the email.")
ARABIC = "Now translate the body of the email into Arabic, and make it right to left."
WAIT = 30.0  # seconds a whole job may take on a busy PC
FILES = [rf"C:\Users\Test\Desktop\Story {i}.docx" for i in range(1, 7)]

# What the live model may write for the first request: the user's words, and the number it knows from the job before.
JOBS = [
    "Draft a Gmail email with a summary of each of the 6 documents and attach the 6 Word documents",
    "Draft a new Gmail email with a summary of each of the six documents and attach all six Word documents.",
    "Create a new Gmail email with summaries of the six Word documents created earlier and attach all six documents.",
    "Create a new email in Gmail with a summary of the six news Word documents on the Desktop and attach the six files.",
    "Create a new Gmail email draft that includes summaries of the 6 Word documents and attach all 6 files to it.",
    "Compose a Gmail draft: a summary for each document, 6 attachments",
    "Create an email with six document summaries and attach the six Word files",
    "Draft a Gmail email. Include 6 summaries, one for each document, and attach 6 Word documents.",
    "Draft a Gmail email with six summaries and six Word documents attached.",
    "Create a new Gmail email with six Word documents attached and a summary of each in the body.",
    "Create a new Gmail draft, add all six Word documents as attachments and write a short summary of each one in the body.",
    "Create a new Gmail email. Attachments: 6 Word documents. Body: a summary of each document.",
    "Write an email in Gmail with the summaries, attaching all of the 6 Word documents just made",
]

USED = [
    *JOBS, MAIL,
    # ------------------------------------------------------------------ English
    "Attach all six Word documents to the email", "Attach six Word documents to a new email", "Send all 6 Word files to Sam",
    "Send Sam six Word documents", "Open all six Word documents", "Move all six Word documents to the Archive folder",
    "Translate all six Word documents into Arabic", "Read all six documents and tell me the main points",
    "Read six Word documents and write an email about them", "Make all six Word documents longer",
    "Print all six Word documents", "Put a summary for each document in the email", "Summarize each document in an email",
    "Write an email with a summary for each Word document, and attach every document",
    "Put a summary of each one in the email and attach the documents", "Write an email to Sam with all six Word documents attached",
    "Put a summary of each of the six documents in the body and attach those documents",
    "Create an email in Gmail with six Word documents", "Write an email to Sam with a short summary and six Word documents",
    "Use the six Word documents on my desktop to write an email", "Compare six Word documents and tell me which one is best",
    "Put all six Word documents in a zip file", "Send an email to Sam with each Word document attached",
    "Write an email to Sam and include all six Word documents", "Attach the Word document of each article to the email",
    "Put a summary of six Word documents in the body of an email", "I want six Word documents attached to the email",
    # ------------------------------------------------------------------ Arabic
    "اعمل ايميل جديد في جيميل، حط ملخص لهاي المستندات وارفقها بالايميل", "اكتب ايميل فيه ملخص لكل مستند وارفق المستندات الستة",
    "ارفق ست مستندات وورد بالايميل", "اعمل ايميل مع ست ملفات وورد مرفقة", "ابعت ست مستندات لسام", "افتح ست مستندات وورد",
    "ترجم ست مستندات وورد للعربي", "انقل كل المستندات الستة على مجلد الأرشيف",
    # ------------------------------------------------------------------ Spanish
    "Crea un correo nuevo en Gmail, pon un resumen de esos documentos y adjúntalos al correo",
    "Redacta un correo con un resumen de cada documento y adjunta todos los seis documentos de Word",
    "Redacta un correo con un resumen de cada documento y adjunta seis documentos de Word",
    "Crea un correo con seis documentos de Word adjuntos", "Envía seis documentos de Word a Sam", "Abre seis documentos de Word",
    "Traduce seis documentos de Word al árabe", "Mueve seis documentos de Word a la carpeta Archivo",
    # ------------------------------------------------------------------ French
    "Crée un nouvel e-mail Gmail, mets un résumé de ces documents et joins-les à l'e-mail",
    "Rédige un e-mail avec un résumé de chaque document et joins six documents Word",
    "Crée un e-mail avec six documents Word en pièces jointes", "Envoie six documents Word à Sam", "Ouvre six documents Word",
    "Traduis six documents Word en arabe", "Déplace tous les six documents Word dans le dossier Archives",
    # ------------------------------------------------------------------ Dutch
    "Maak een nieuwe Gmail-e-mail, zet er een samenvatting van die documenten in en voeg ze toe aan de e-mail",
    "Maak een e-mail met een samenvatting van elk document en voeg alle zes Word-documenten als bijlage toe",
    "Maak een e-mail met zes Word-documenten als bijlage", "Stuur zes Word-documenten naar Sam", "Open zes Word-documenten",
    "Vertaal zes Word-documenten naar het Arabisch", "Verplaats alle zes Word-documenten naar de map Archief",
]

MADE = [
    "Make six documents and attach them to an email", "Write six Word documents about cats and attach them to an email",
    "Create six Word documents and attach all six documents to a new Gmail email",
    "Take the top six news articles, put a summary of each in its own Word document, then attach all six documents to an email",
    "Summarize the six articles in six Word documents and email them to Sam",
    "Summarize them in six Word documents", "Put the summaries in six Word documents and send them to Sam",
    "I want six Word documents on my desktop", "Make a set of six Word documents", "Summarize the articles, for a total of six Word documents",
    "Make all six Word documents now", "Create six news Word documents", "Translate them into six new Word documents",
    "Write me six Word documents to attach to the email", "Open the six stories and write six Word documents about them",
    "Open the top six stories, summarize each in its own Word file and attach the documents to an email",
    "Read the six documents and make a shorter version of each in a new Word document",
    "Translate the six documents into Arabic and save them as new Word documents, one for each",
    "Take the top six news articles, summarize them and save all six Word documents on my desktop",
    "اعمل ست مستندات وورد وارفقها بايميل", "لخص أهم ست أخبار، كل خبر في ملف وورد لحاله، وارفق الملفات بايميل",
    "Haz seis documentos de Word y adjúntalos a un correo",
    "Resume las seis noticias, cada una en un documento de Word, y adjunta los documentos a un correo",
    "Fais six documents Word et joins-les à un e-mail",
    "Résume les six articles, chaque résumé dans un document Word, et joins les documents à un e-mail",
    "Maak zes Word-documenten en voeg ze toe aan een e-mail",
    "Vat de zes artikelen samen, elk in een eigen Word-document, en voeg de documenten toe aan een e-mail",
]


# --------------------------------------------------------------------------- 1. the words


@pytest.mark.parametrize("text", USED)
def test_documents_that_are_used_are_not_counted_as_documents_to_make(text):
    asked = items_asked(text)
    assert not {"documents", "tabs", "emails", "summaries"} & set(asked), asked
    assert spread(text).kind != EACH and counted.told(asked, spread(text), text) == ""
    assert counted.only_uses("documents", text) or not counted.speaks_of("documents", text)


@pytest.mark.parametrize("text", MADE)
def test_documents_to_make_and_then_attach_are_still_counted(text):
    assert items_asked(text).get("documents") == 6 and spread(text).kind == EACH
    assert not counted.only_uses("documents", text)


@pytest.mark.parametrize("text", [
    "Summarize the six open tabs", "Close all six tabs", "Close six tabs", "Read all six tabs and write one summary",
    "Open five emails and tell me what they say", "Translate five emails into Arabic", "Forward three emails to Sam",
    "Write an email to Sam and attach a presentation with five slides", "Translate a presentation with five slides into Arabic",
    "Open five slides", "Write an email and attach an Excel file with three sheets", "Send Sam an Excel workbook with three sheets",
    "Cierra seis pestañas", "Ferme six onglets", "Sluit zes tabbladen", "سكر ست تبويبات",
    "Escribe un correo y adjunta una presentación de cinco diapositivas", "Écris un e-mail et joins une présentation de cinq diapositives",
    "Schrijf een e-mail en stuur een presentatie met vijf dia's mee"])
def test_tabs_sheets_slides_and_emails_that_are_used_are_not_counted(text):
    asked = items_asked(text)
    assert not {"documents", "tabs", "sheets", "slides", "emails"} & set(asked), asked


@pytest.mark.parametrize("text, kind, n", [
    ("Make a presentation with five slides and attach it to an email", "slides", 5),
    ("Create an Excel workbook with three sheets and email it to Sam", "sheets", 3),
    ("Read the report and write three emails about it", "emails", 3),
    ("Write an email to each of these three people and attach the Word document", "emails", 3),
    ("Close all the tabs, then open the top six stories, each in its own tab", "tabs", 6)])
def test_things_made_first_and_then_used_are_still_counted(text, kind, n):
    assert items_asked(text).get(kind) == n


def test_voxlings_own_notes_in_a_job_are_not_the_request():
    """``hand_over.job_text`` puts what was said before, and what was done, behind the user's words."""
    job = ("Attach them to an email\n(Said before it, oldest first; it only tells what those words mean: User: Make a Word document for "
           "each of the six articles / Voxling: Done.)\n(Done for it already, never repeat it: Make 6 Word documents.)")
    assert items_asked(job) == {} and not spread(job)
    assert items_asked(f"{job} + Make three Word documents") == {"documents": 3}


# --------------------------------------------------------------------------- 2. the user's two requests, in a conversation


def _stand_in(name: str, result: SkillResult, calls: list) -> FunctionSkill:
    """Takes the arguments of the mail skills, keeps them and answers ``result``."""
    async def do(args, _ctx):
        calls.append((name, dict(args)))
        return result

    return FunctionSkill(name, f"Stand-in for {name}.", {"type": "object", "properties": {
        "service": {"type": "string"}, "attachments": {"type": "array", "items": {"type": "string"}}, "url": {"type": "string"},
        **{k: {"type": "boolean"} for k in ("summary", "edit", "rtl")}, "translate_to": {"type": "string"}}}, do,
        describe_fn=lambda _a: f"Use {name}")


def _world(calls: list) -> dict[str, FunctionSkill]:
    draft = SkillResult(True, "The email is open in Gmail with 6 files attached. Not sent: the draft stays for the user.",
                        {"service": "Gmail", "attachments": FILES, "done": [["web.mail_draft", "Drafted."]],
                         "email": {"subject": "Six stories", "attachments": [f"Story {i}.docx" for i in range(1, 7)]}}, verified=True)
    turned = SkillResult(True, "Changed the email already open in Gmail.", {"service": "Gmail", "edit": True, "changed": ["body"],
                                                                          "direction": "rtl"}, verified=True)
    made = SkillResult(True, "Made.", {"documents": [{"path": rf"C:\Users\Test\Desktop\Again {i}.docx"} for i in range(6)]}, verified=True)
    return {name: _stand_in(name, out, calls) for name, out in (
        ("web.mail_with_files", draft), ("web.mail_draft", turned), ("office.word_many", made), ("web.articles_to_docs", made),
        ("web.open", SkillResult(True, "Opened.", {"url": "https://mail.google.com/mail/u/0/"}, verified=True)))}


def _finish(text: str = "The draft is open with the six documents attached.") -> list[dict]:
    return [fcall(job_worker.FINISH, ok=True, summary=text)]


@pytest.mark.parametrize("job", JOBS)
def test_the_email_with_the_six_documents_is_complete(monkeypatch, caplog, job):
    calls: list = []
    model = ScriptModel([[fcall("web.mail_with_files", service="gmail", attachments=FILES, summary=True)], _finish(), _finish()])

    async def main():
        h, _made = _brain(monkeypatch, model, _world(calls))
        await h.session.start()
        await _say(h, MAIL)
        assert (await _hand(h, job, "d1"))["started"] is True
        await live.until(lambda: any("[Voxling] Outcome" in t for t in h.backend.texts), WAIT)
        assert h.session.task_outcomes == ["verified"], h.backend.texts[-1]
        end = h.session.final.end
        assert end.complete and not end.missing and not end.todo and "with 6 files attached" in end.text()
        await h.session.stop()

    with caplog.at_level(logging.INFO):
        live.run(main())
    assert [name for name, _a in calls] == ["web.mail_with_files"], "nothing is made a second time"
    assert len(model.seen) == 2 and "sent back" not in caplog.text
    first = model.seen[0][0]["parts"][0]["text"]
    assert "Counted from the user's own words" not in first, first


@pytest.mark.parametrize("second", [
    "Translate the email body into Arabic and make it right to left",
    "Translate the body of the Gmail draft with the six Word documents attached into Arabic, right to left"])
def test_a_second_request_that_joins_the_job_is_complete_too(monkeypatch, second):
    calls: list = []
    gate = asyncio.Event()

    class Model(ScriptModel):
        async def next(self, system, tools, contents):
            if len(self.seen) == 1:
                await gate.wait()  # the job still runs when the user goes on
            return await super().next(system, tools, contents)

    model = Model([[fcall("web.mail_with_files", service="gmail", attachments=FILES, summary=True)],
                   [fcall("web.mail_draft", edit=True, translate_to="Arabic", rtl=True)], _finish("The body is in Arabic."), _finish()])

    async def main():
        h, _made = _brain(monkeypatch, model, _world(calls))
        await h.session.start()
        await _say(h, MAIL)
        assert (await _hand(h, JOBS[1], "d1"))["started"] is True
        await live.until(lambda: len(calls) == 1, WAIT)
        await _say(h, ARABIC)
        out = await _hand(h, second, "d2")
        assert out["started"] is True and out.get("added") is True, out
        gate.set()
        await live.until(lambda: any("[Voxling] Outcome" in t for t in h.backend.texts), WAIT)
        assert h.session.task_outcomes == ["verified"], h.backend.texts[-1]
        assert not h.session.final.end.missing if h.session.final.end is not None else True
        await h.session.stop()

    live.run(main())
    assert [name for name, _a in calls] == ["web.mail_with_files", "web.mail_draft"] and len(model.seen) == 3


# --------------------------------------------------------------------------- 3. what is there decides, whatever the words gave


@pytest.fixture
def on_disk(monkeypatch):
    monkeypatch.setattr(end_state, "EXISTS", lambda _path: True)


def _done(name: str, data: dict | None = None, *, summary: str = "Done.", **args: Any) -> Step:
    return Step(name, args, {"ok": True, "status": "done", "skill": name, "verified": True, "summary": summary, "data": data or {}})


def _end(request: str, *steps: Step, also: str = "") -> end_state.EndState:
    return asyncio.run(end_state.look(steps, request=request, also=also))


SIX = "Make six Word documents"


@pytest.mark.parametrize("steps", [
    [_done("web.mail_with_files", {"attachments": FILES})],
    [_done("web.mail_attach", {"attached": [f"Story {i}.docx" for i in range(1, 7)]})],
    [_done("web.mail_draft", {}, attachments=FILES)],
    [_done("office.word_rewrite", {"documents": [{"path": p} for p in FILES]})],
    [_done("office.word_save", {"document": f"Story {i}.docx", "path": FILES[i - 1]}) for i in range(1, 7)]])
def test_files_attached_to_a_draft_or_changed_count_as_there(on_disk, steps):
    end = _end(SIX, *steps)
    assert not end.missing and not end.todo, end


def test_files_that_were_only_read_count_as_there_when_the_number_is_the_live_models(on_disk):
    read = [_done("office.word_read", {"documents": [{"path": p, "document": p[-12:]} for p in FILES]}, paths=FILES)]
    assert not _end("Do that for all of them", *read, also="Six Word documents: tell what they say").missing
    # ... and never when the user asked for documents of their own
    end = _end("Make a shorter version of each of these six documents, each in a new Word document", *read)
    assert end.missing == ["6 of the 6 Word documents"], end


def test_a_file_that_is_attached_too_does_not_stand_in_for_one_that_was_not_made(on_disk):
    five = _done("office.word_many", {"documents": [{"path": p} for p in FILES[:5]]})
    mail = _done("web.mail_with_files", {"attachments": [*FILES[:5], r"C:\Users\Test\Documents\My CV.docx"]})
    end = _end("Make six Word documents and attach them to an email with my CV", five, mail)
    assert end.missing == ["1 of the 6 Word documents"], end


def test_the_users_words_come_before_the_text_of_the_job(on_disk):
    mail = _done("web.mail_draft", {})
    # The live model asks for more than the user did: they speak of documents that are there.
    assert not _end(MAIL, mail, also="Create six Word documents with the summaries, then email them").missing
    # The user's words name no documents at all: the job's text tells what "that" is.
    assert _end("Yes, do that", also="Create six Word documents with the summaries").missing == ["6 of the 6 Word documents"]


# --------------------------------------------------------------------------- 4. never made a second time


def _worker(request: str, begun: str, steps: list[Step], todo: list, calls: list) -> tuple[Any, ScriptModel]:
    """A worker whose look at the end says, wrongly, that documents are missing and how to make them."""
    model = ScriptModel([_finish(), _finish()])

    class Host:
        def look_begin(self) -> dict:
            return {"request": begun, "job": request, "steps": steps, "since": 0.0}

        async def step(self, _name, args):
            calls.append(args["name"])
            return {"ok": True, "status": "done", "skill": args["name"], "verified": True, "summary": "Made.", "data": {}}

        async def final_look(self, _begun, _job, _steps, *, said_done=True):
            return end_state.EndState(there=["an email draft"], missing=["6 of the 6 Word documents"], todo=list(todo), changed=True)

    names = ("office.word_new", "office.word_many", "web.articles_to_docs", "web.open")
    worker = job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=Host().step,
                                  skills={n: _skill(n, SkillResult(True, "x")) for n in names})
    return asyncio.run(worker.run(request)), model


TODO = [("office.word_many", {"documents": [{"title": "Story 1"}]}), ("web.articles_to_docs", {"urls": ["https://example.com/1"], "count": 1})]


@pytest.mark.parametrize("words, job", [(MAIL, JOBS[1]), (MAIL, SIX), ("Yes, do that", JOBS[2]), (USED[-1], USED[-1])])
def test_the_worker_never_makes_documents_for_a_request_that_only_uses_them(words, job):
    calls: list = []
    _worker(job, words, [], TODO, calls)
    assert calls == []


def test_the_worker_still_makes_what_was_asked_for():
    calls: list = []
    _worker("Make six Word documents and attach them to an email", "Make six Word documents and attach them to an email", [], TODO, calls)
    assert calls[:2] == ["office.word_many", "web.articles_to_docs"]
    calls = []
    _worker(JOBS[1], MAIL, [], [("web.open", {"urls": ["https://example.com/1"]})], calls)
    assert calls[:1] == ["web.open"], "other things are not held back"


def test_a_page_opened_on_the_way_is_never_made_into_a_document(on_disk):
    """With the false count, the open Gmail page would have been summarised in a document "to make what is missing"."""
    steps = [_done("web.open", {"url": "https://mail.google.com/mail/u/0/#inbox"}), _done("web.mail_with_files", {"attachments": FILES[:5]})]
    for request, also in ((MAIL, JOBS[1]), ("Yes, do that", JOBS[2]), (SIX + " with a summary", "")):
        assert not _end(request, *steps, also=also).todo


# --------------------------------------------------------------------------- 5. the log says what is missing


def test_the_log_names_the_kinds_that_are_missing_and_nothing_of_the_users(on_disk, caplog):
    page = {"links": [{"url": f"https://secret.example.com/{i}", "text": f"Private headline number {i}"} for i in range(6)],
            "documents": [{"path": FILES[0]}], "read": 6, "asked": 6}
    request = "Open the top six stories, each in its own tab, and put each in its own Word document called Private"
    with caplog.at_level(logging.INFO, logger="voxling.skills.end"):
        end = _end(request, _done("web.articles_to_docs", page), _done("web.open", {"urls": ["https://secret.example.com/0"]}))
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("end of the job"))
    assert len(end.missing) == 2 and end.short == ["documents 5 of 6", "tabs 5 of 6"], end
    assert line.endswith("missing: documents 5 of 6, tabs 5 of 6"), line
    assert "Private" not in line and "example" not in line and "Story" not in line and "Desktop" not in line


def test_the_log_says_nothing_of_missing_things_when_all_is_there(on_disk, caplog):
    with caplog.at_level(logging.INFO, logger="voxling.skills.end"):
        _end(MAIL, _done("web.mail_with_files", {"attachments": FILES}), also=JOBS[1])
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("end of the job"))
    assert "1 there, 0 missing" in line and "missing:" not in line


def test_the_worker_logs_the_kinds_too(caplog):
    calls: list = []
    with caplog.at_level(logging.INFO, logger="voxling.live.worker"):
        _out, model = _worker("Make six Word documents", "Make six Word documents", [], [], calls)
    assert "sent back once" in caplog.text and json.dumps(model.seen[1][-1]).count("Still missing")
