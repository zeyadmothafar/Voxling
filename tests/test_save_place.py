"""Where Voxling saves the files it makes (``voxling.core.save_place``): the user's words in five languages, the
once-per-request question, the folder from Settings, " (2)" instead of replacing, refused system folders, and
the same rules through the skill runner, a typed request, a Live conversation, Settings and the receipt.
Temporary folders only; Qt offscreen; nothing touches the user's own files."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core import private, save_place
from voxling.core.save_place import NeedPlace, Place, PlaceRefused, SaveJob, answer_of, understand
from voxling.skills import files as _files  # noqa: F401 - registers files.write
from voxling.skills.base import REGISTRY, SkillContext
from voxling.skills.runner import DraftTracker, SkillRunner

QUESTION = save_place.QUESTION


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "profile"
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        (h / name).mkdir(parents=True)
    return h


def _settings(**kw):
    values = {"save_ask": True, "save_folder": "", "confirmations": True}
    values.update(kw)
    return SimpleNamespace(**values)


def _ctx(home: Path, settings=None, **kw) -> SkillContext:
    return SkillContext(settings=settings or _settings(), home=home, **kw)


def _resolve(home, job, raw, settings=None, **kw):
    token = save_place.JOB.set(job)
    try:
        return save_place.resolve(_ctx(home, settings), raw, settings=settings or _settings(), **kw)
    finally:
        save_place.JOB.reset(token)


# =========================================================================== the user's words


@pytest.mark.parametrize("said, kind, value", [
    # English
    ("desktop", "known", "Desktop"), ("Downloads", "known", "Downloads"), ("my documents", "known", "Documents"),
    ("put it on the desktop please", "known", "Desktop"), ("wherever you like", "default", ""),
    ("you choose", "default", ""), ("the Voxling folder", "default", ""), ("somewhere else", "elsewhere", ""),
    ("same folder as the Excel file", "same_as", "excel"), ("next to the Word document", "same_as", "word"),
    ("save it here", "here", ""),
    # Arabic
    ("سطح المكتب", "known", "Desktop"), ("على سطح المكتب", "known", "Desktop"), ("في التنزيلات", "known", "Downloads"),
    ("المستندات", "known", "Documents"), ("أي مكان", "default", ""), ("على راحتك", "default", ""),
    ("مكان آخر", "elsewhere", ""), ("نفس مجلد ملف الإكسل", "same_as", "excel"), ("هنا", "here", ""),
    # Spanish
    ("en el escritorio", "known", "Desktop"), ("descargas", "known", "Downloads"), ("mis documentos", "known", "Documents"),
    ("donde quieras", "default", ""), ("me da igual", "default", ""), ("otra carpeta", "elsewhere", ""),
    ("en la misma carpeta que el Excel", "same_as", "excel"),
    # French
    ("sur le bureau", "known", "Desktop"), ("téléchargements", "known", "Downloads"), ("mes documents", "known", "Documents"),
    ("où tu veux", "default", ""), ("peu importe", "default", ""), ("ailleurs", "elsewhere", ""),
    ("dans le même dossier que le fichier Excel", "same_as", "excel"),
    # Dutch
    ("op het bureaublad", "known", "Desktop"), ("downloads", "known", "Downloads"), ("mijn documenten", "known", "Documents"),
    ("waar je wilt", "default", ""), ("maakt niet uit", "default", ""), ("ergens anders", "elsewhere", ""),
    ("in dezelfde map als het Excel-bestand", "same_as", "excel"),
])
def test_answers_to_where_should_i_save_it(said, kind, value):
    place = answer_of(said)
    assert place is not None and (place.kind, place.value) == (kind, value), place


@pytest.mark.parametrize("said, name", [
    ("the Projects folder on D", "Projects"), ("مجلد المشاريع على القرص D", "المشاريع"),
    ("la carpeta Proyectos en D", "Proyectos"), ("le dossier Projets sur D", "Projets"),
    ("de map Projecten op D", "Projecten"),
])
def test_a_named_folder_on_a_drive_in_every_language(said, name):
    assert answer_of(said) == Place("named", name, "D")


def test_a_written_out_folder_and_a_bare_drive():
    assert answer_of(r"D:\Work\Notes") == Place("path", r"D:\Work\Notes")
    assert answer_of("D drive") == Place("path", "D:\\")
    assert understand(r"save the summary to D:\Work please") == [Place("path", r"D:\Work")]
    assert understand(r"save it to D:\My Files\Notes and open it") == [Place("path", r"D:\My Files\Notes")]


@pytest.mark.parametrize("request_text", [
    "summarize this youtube video and save it as a text file", "make 5 pictures for a presentation about cats",
    r"summarize D:\docs\report.pdf into a text file",  # a file to read, not a place to save
    "open the desktop app", "summarize my documents", "convert the documents to PDF", "make a picture in a minute",
    "put the logo next to the title", "make the default chart", "find it anywhere",
])
def test_a_request_that_names_no_place(request_text):
    assert understand(request_text) == []


@pytest.mark.parametrize("request_text, value", [
    ("summarize this video and save it on my desktop", "Desktop"),
    ("resume este vídeo y guárdalo en el escritorio", "Desktop"),
    ("لخص الفيديو واحفظه على سطح المكتب", "Desktop"),
    ("fais un résumé et enregistre-le dans téléchargements", "Downloads"),
    ("maak een samenvatting en zet hem op het bureaublad", "Desktop"),
])
def test_a_request_that_names_a_place_in_each_language(request_text, value):
    assert understand(request_text) == [Place("known", value)]


def test_a_folder_the_request_creates_is_named_by_its_own_name():
    assert understand("create a folder called Taxes and save the file in it") == [Place("named", "Taxes")]
    assert understand("make a new folder on the desktop") == [Place("known", "Desktop")]


def test_a_typed_answer_to_the_question_is_read_from_the_follow_up_request():
    job = SaveJob('summarize this video\n(You asked: "Where should I save it?" The user answered: "on the desktop")')
    assert job.places() == [Place("known", "Desktop")]


# =========================================================================== one request's folder


def test_with_ask_on_and_no_place_voxling_asks_once_then_uses_the_answer_for_every_file(home):
    job = SaveJob("make five pictures and a deck about cats")
    with pytest.raises(NeedPlace) as asked:
        _resolve(home, job, "cat.png", folder_only=True)
    assert asked.value.question == QUESTION and job.waiting
    assert not job.hear("tell me a joke") and job.waiting  # not an answer
    assert job.hear("on the desktop") and not job.waiting
    first = _resolve(home, job, "cat 1.png", folder_only=True)
    assert first == home / "Desktop" / "cat 1.png"
    # the other files of the same request: no second question, the same folder
    for i in range(2, 6):
        assert _resolve(home, job, f"cat {i}.png", folder_only=True).parent == home / "Desktop"
    assert _resolve(home, job, r"Documents\deck.pptx", exts=("pptx",), default_ext="pptx").parent == home / "Desktop"


def test_a_place_named_in_the_request_is_used_without_asking(home):
    job = SaveJob("summarize the video and save it in downloads")
    assert _resolve(home, job, "summary.txt") == home / "Downloads" / "summary.txt"
    assert not job.asked


def test_wherever_you_like_means_the_folder_from_settings(home):
    job = SaveJob("write a poem")
    with pytest.raises(NeedPlace):
        _resolve(home, job, "poem.txt")
    job.hear("wherever you like")
    assert _resolve(home, job, "poem.txt") == home / "Documents" / "Voxling" / "poem.txt"


def test_with_ask_off_new_files_go_to_the_settings_folder(home, tmp_path):
    job = SaveJob("write a poem")
    target = _resolve(home, job, r"Desktop\poem.txt", _settings(save_ask=False))
    assert target == home / "Documents" / "Voxling" / "poem.txt"  # the model's own folder choice is not the user's
    chosen = home / "My saves"  # (a folder outside the stand-in profile would count as another user's)
    job = SaveJob("write a poem")
    assert _resolve(home, job, "poem.txt", _settings(save_ask=False, save_folder=str(chosen))) == chosen / "poem.txt"


def test_an_existing_file_is_never_replaced_silently(home):
    folder = home / "Documents" / "Voxling"
    folder.mkdir(parents=True)
    (folder / "summary.txt").write_text("yesterday")
    (folder / "summary (2).txt").write_text("also yesterday")
    job = SaveJob("summarize it")
    assert _resolve(home, job, "summary.txt", _settings(save_ask=False)) == folder / "summary (3).txt"


def test_office_saves_over_the_models_own_existing_file_still_ask_first(home):
    (home / "Desktop" / "Budget.xlsx").write_text("x")
    job = SaveJob("save the budget on the desktop")
    out = _resolve(home, job, r"Desktop\Budget.xlsx", exts=("xlsx",), default_ext="xlsx", replace_ok=True)
    assert out == home / "Desktop" / "Budget.xlsx"  # office.excel_save's own risk asks before replacing it
    job = SaveJob("save the budget on the desktop")
    assert _resolve(home, job, r"Desktop\Budget", exts=("xlsx",), default_ext="xlsx") == \
        home / "Desktop" / "Budget (2).xlsx"


@pytest.mark.skipif(os.name != "nt", reason="Windows folders")
@pytest.mark.parametrize("folder", [os.environ.get("SystemRoot", r"C:\Windows"), r"C:\Program Files\Thing",
                                    os.environ.get("ProgramData", r"C:\ProgramData")])
def test_windows_and_program_folders_are_refused_with_a_plain_sentence(home, folder):
    job = SaveJob(f"save it to {folder}")
    with pytest.raises(PlaceRefused) as refused:
        _resolve(home, job, "notes.txt")
    assert "Windows or program folder" in refused.value.message
    with pytest.raises(PlaceRefused):
        save_place.check_folder(Path(folder), _ctx(home))


def test_the_top_of_a_drive_and_voxlings_own_data_are_refused(home, tmp_path, monkeypatch):
    with pytest.raises(PlaceRefused) as refused:
        save_place.check_folder(Path("D:\\"), _ctx(home))
    assert "not straight onto" in refused.value.message
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "vh"))
    with pytest.raises(PlaceRefused):
        save_place.check_folder(tmp_path / "vh" / "data", _ctx(home))


def test_a_settings_folder_that_may_not_be_used_falls_back_to_documents_voxling(home):
    bad = _settings(save_folder=os.environ.get("SystemRoot", r"C:\Windows"))
    assert save_place.default_folder(bad, _ctx(home)) == home / "Documents" / "Voxling"


def test_the_projects_folder_on_a_drive_and_a_folder_by_name(home, tmp_path, monkeypatch):
    drive = home / "drive_d"
    (drive / "Work" / "Projects").mkdir(parents=True)
    monkeypatch.setattr(save_place, "DRIVE_ROOT", lambda letter: drive)
    job = SaveJob("make a deck")
    with pytest.raises(NeedPlace):
        _resolve(home, job, "deck.pptx")
    job.hear("the Projects folder on D")
    assert _resolve(home, job, "deck.pptx") == drive / "Work" / "Projects" / "deck.pptx"
    (home / "Documents" / "School").mkdir()
    job = SaveJob("write my essay and put it in my School folder")
    assert _resolve(home, job, "essay.txt") == home / "Documents" / "School" / "essay.txt"
    job = SaveJob("make a deck")
    with pytest.raises(NeedPlace):
        _resolve(home, job, "deck.pptx")
    job.hear("the Nowhere folder on D")
    with pytest.raises(NeedPlace) as again:
        _resolve(home, job, "deck.pptx")
    assert 'could not find a folder called "Nowhere" on D:' in again.value.question


def test_same_folder_as_the_excel_file(home, monkeypatch):
    book = home / "Downloads" / "sales.xlsx"
    book.write_text("x")
    job = SaveJob("summarize sales.xlsx in a Word document")
    job.note_source(book)
    with pytest.raises(NeedPlace):
        _resolve(home, job, "summary.docx")
    job.hear("same folder as the Excel file")
    assert _resolve(home, job, "summary.docx") == home / "Downloads" / "summary.docx"
    # nothing this request opened: the open workbook's folder in Excel
    monkeypatch.setattr(save_place, "OFFICE_FOLDER", lambda app: home / "Music" if app == "excel" else None)
    job = SaveJob("make a chart picture and save it in the same folder as the Excel file")
    assert _resolve(home, job, "chart.png") == home / "Music" / "chart.png"
    monkeypatch.setattr(save_place, "OFFICE_FOLDER", lambda app: None)
    job = SaveJob("make a chart picture and save it in the same folder as the Excel file")
    with pytest.raises(NeedPlace) as which:
        _resolve(home, job, "chart.png")
    assert which.value.question == save_place.WHICH_FILE


def test_somewhere_else_asks_which_folder(home):
    job = SaveJob("write a poem")
    with pytest.raises(NeedPlace):
        _resolve(home, job, "poem.txt")
    job.hear("somewhere else")
    with pytest.raises(NeedPlace) as again:
        _resolve(home, job, "poem.txt")
    assert again.value.question == save_place.WHICH_FOLDER and job.waiting
    job.hear(str(home / "Music"))
    assert _resolve(home, job, "poem.txt") == home / "Music" / "poem.txt"


def test_a_private_conversation_always_asks_even_with_ask_off(home, monkeypatch):
    monkeypatch.setattr(private, "active", lambda: True)
    job = SaveJob("draw a cat")
    with pytest.raises(NeedPlace):
        _resolve(home, job, "", _settings(save_ask=False), folder_only=True)


def test_practice_never_asks_and_outside_a_request_nothing_changes(home):
    job = SaveJob("write a poem")
    assert _resolve(home, job, "poem.txt", mode="dry-run") == home / "Documents" / "Voxling" / "poem.txt"
    assert not (home / "Documents" / "Voxling").exists()
    assert _resolve(home, None, r"Desktop\poem.txt") == home / "Desktop" / "poem.txt"
    literal = SaveJob("do files.write")
    literal.literal = True  # quick commands and undo: their paths as written
    assert _resolve(home, literal, r"Desktop\poem.txt") == home / "Desktop" / "poem.txt"


# =========================================================================== through the skill runner


def _runner(home, **settings) -> SkillRunner:
    return SkillRunner(_settings(**settings), home=home, registry={"files.write": REGISTRY["files.write"]})


def _call(r: SkillRunner, args: dict, mode: str = "background") -> dict:
    return asyncio.run(r.call("files.write", args, mode=mode))


def test_the_runner_asks_before_files_write_and_then_saves_where_the_user_said(home):
    from voxling.brain.receipt import CURRENT, JobLedger

    r = _runner(home)
    r.drafts = DraftTracker("summarize this YouTube video and save it as a text file")
    ledger = JobLedger()
    token = CURRENT.set(ledger)
    try:
        out = _call(r, {"path": r"Documents\summary.txt", "text": "the summary"})
        assert out["status"] == "asking" and not out["ok"] and out["data"]["needs_place"]
        assert out["data"]["question"] == QUESTION and QUESTION in out["summary"]
        assert not list(home.rglob("summary.txt")), "nothing is saved before the answer"
        assert ledger.entries == [], "a question is not a change or a failure in the receipt"
        assert r.drafts.save.hear("desktop")
        out = _call(r, {"path": r"Documents\summary.txt", "text": "the summary"})
        assert out["ok"] and out["status"] == "done"
        saved = home / "Desktop" / "summary.txt"
        assert saved.read_text() == "the summary"
        assert out["data"]["saved_to"] == str(saved) and str(saved) in out["summary"]
        assert len(ledger.entries) == 1 and ledger.entries[0].where == [str(saved)]
        # a second file of the same request: no question, the same folder, never over the first one
        out = _call(r, {"path": "summary.txt", "text": "again"})
        assert out["ok"] and Path(out["data"]["path"]) == home / "Desktop" / "summary (2).txt"
    finally:
        CURRENT.reset(token)


def test_the_runner_refuses_a_system_folder(home):
    r = _runner(home)
    windows = os.environ.get("SystemRoot", r"C:\Windows")
    r.drafts = DraftTracker(f"save a note to {windows}\\Temp")
    out = _call(r, {"path": "note.txt", "text": "x"})
    assert out["status"] == "denied" and "Windows or program folder" in out["error"]


def test_practice_describes_the_save_without_asking(home):
    r = _runner(home)
    r.drafts = DraftTracker("write a poem")
    out = _call(r, {"path": "poem.txt", "text": "x"}, mode="dry-run")
    assert out["status"] == "practice" and not list(home.rglob("poem.txt"))


# =========================================================================== a typed request


def test_a_typed_request_asks_then_the_answer_saves_it(home):
    from tests.test_brain_loop import make, run

    turns = [['do files.write {"path": "summary.txt", "text": "the summary"}'],
             [f'ask "{QUESTION}"'],
             ['do files.write {"path": "summary.txt", "text": "the summary"}', 'done "Saved the summary."']]
    brain, _cap, _shell, _els, _inp, ev, planner, _ = make(
        turns, skills={"files.write": REGISTRY["files.write"]}, verify="yes: saved")
    brain.skills.home = home
    request = "summarize this video and save it as a text file"
    out = run(brain.run(request, "background"))
    assert out.state == "waiting" and out.question == QUESTION
    assert "Not saved yet" in planner.messages[1][1].text, "the model is told to ask"
    assert not list(home.rglob("summary.txt"))
    # the controller hands the answer back with the request (Controller._pending_question)
    out = run(brain.run(f'{request}\n(You asked: "{QUESTION}" The user answered: "desktop")', "background"))
    assert out.state == "done" and (home / "Desktop" / "summary.txt").read_text() == "the summary"


# =========================================================================== a Live conversation


async def _skill(h, call_id: str, args: dict) -> dict:
    from voxling.brain.live.base import LiveEvent
    from tests.test_live_session import until

    h.backend.push(LiveEvent("tool_call", call_id=call_id, name="skill",
                             args={"name": "files.write", "args": json.dumps(args)}))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)


def test_live_skill_save_asks_first_and_the_spoken_answer_places_every_file(home):
    from tests.test_live_session import make, run, say_line

    async def main():
        h = make(skills={"files.write": REGISTRY["files.write"]}, save_ask=True)
        h.session.tools.skills.home = home
        await h.session.start()
        try:
            await say_line(h, "summarize this video and save it as a text file")
            out = await _skill(h, "s1", {"path": "summary.txt", "text": "the summary"})
            assert out["status"] == "asking" and out["data"]["needs_place"] and QUESTION in out["summary"]
            assert QUESTION in h.ev.said, "the question shows beside the orb"
            assert not list(home.rglob("summary.txt"))
            await say_line(h, "on the desktop")
            out = await _skill(h, "s2", {"path": "summary.txt", "text": "the summary"})
            assert out["ok"], out
            assert (home / "Desktop" / "summary.txt").read_text() == "the summary"
            assert out["data"]["saved_to"] == str(home / "Desktop" / "summary.txt")
            out = await _skill(h, "s3", {"path": "notes.txt", "text": "notes"})
            assert out["ok"] and (home / "Desktop" / "notes.txt").exists(), "asked once per request"
        finally:
            await h.session.stop()

    run(main())


def test_live_a_place_in_the_request_saves_without_asking(home):
    from tests.test_live_session import make, run, say_line

    async def main():
        h = make(skills={"files.write": REGISTRY["files.write"]}, save_ask=True)
        h.session.tools.skills.home = home
        await h.session.start()
        try:
            await say_line(h, "write a short poem and put it in my downloads folder")
            out = await _skill(h, "s1", {"path": "poem.txt", "text": "roses"})
            assert out["ok"] and (home / "Downloads" / "poem.txt").read_text() == "roses"
        finally:
            await h.session.stop()

    run(main())


# =========================================================================== the setting


def test_config_defaults_and_loading(tmp_path):
    from voxling.core.config import Settings, load_settings, save_settings

    s = Settings()
    assert s.save_ask is True and s.save_folder == ""
    s.save_ask, s.save_folder = False, str(tmp_path / "Saves")
    path = tmp_path / "settings.json"
    save_settings(s, path)
    back = load_settings(path)
    assert back.save_ask is False and back.save_folder == str(tmp_path / "Saves")
