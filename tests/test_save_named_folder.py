"""A folder the user names is the folder used, and the closing sentence says where a file really is.

27 Dec 2026: "Save it as Electric cars with pictures in my Documents, Voxling demo folder". The five pictures came first,
with no folder of their own, and settled the request on Documents; the deck's own path was then changed to Documents too,
and the sentence, written with that same step, still said Documents\\Voxling demo.
Fake Office apps and temporary folders only."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_brain_loop import make, run
from tests.test_skills_office import Collection, FakeCom, FakePowerPoint
from voxling.core import save_place
from voxling.core.save_place import NeedPlace, Place, SaveJob, answer_of, later_place, true_place, understand
from voxling.skills import files as _files  # noqa: F401 - registers files.write
from voxling.skills import office
from voxling.skills.base import REGISTRY, FunctionSkill, SkillContext, SkillResult
from voxling.skills.runner import DraftTracker, SkillRunner

REQUEST = ("Make a five-slide presentation about electric cars with a generated picture on every slide. Save it as "
           "Electric cars with pictures in my Documents, Voxling demo folder, and open it in PowerPoint.")
DEMO = Place("named", "Voxling demo", inside="Documents")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "profile"
    for name in ("Desktop", "Documents/Voxling demo", "Downloads", "Pictures", "Music", "Videos"):
        (h / name).mkdir(parents=True)
    return h


def _settings(**kw):
    return SimpleNamespace(**{"save_ask": True, "save_folder": "", "confirmations": True, **kw})


class PowerPoint(FakePowerPoint):
    """The fake with a presentation that can be saved, as the real one names it afterwards."""

    @property
    def Presentations(self):
        decks = FakePowerPoint.Presentations.fget(self)
        add = decks.Add

        class Decks(Collection):
            def Add(self, with_window):
                deck = add(with_window)

                def save_as(path, _kind):
                    Path(path).write_text("pptx")
                    deck.FullName, deck.Name, deck.Path = path, Path(path).name, str(Path(path).parent)

                deck.SaveAs = save_as
                return deck

        return Decks(self.decks)


@pytest.fixture
def com():
    layer = FakeCom()
    layer.factories[office.POWERPOINT] = PowerPoint
    previous = office.use_com_layer(layer)
    yield layer
    office.use_com_layer(previous)


async def _pictures(args, ctx):
    folder = Path(args["path"])
    paths = [folder / f"Image {i}.png" for i in range(1, 3)]
    for p in paths:
        p.write_bytes(b"png")
    return SkillResult(True, "Generated 2 images.", {"paths": [str(p) for p in paths]}, verified=True, seen="2 files")


PICTURES = FunctionSkill("images.generate", "Make pictures.", {"type": "object", "properties": {
    "prompts": {"type": "array", "items": {"type": "string"}}, "path": {"type": "string"}}}, _pictures)
SKILLS = {"images.generate": PICTURES, **{n: REGISTRY[n] for n in (
    "files.write", "office.ppt_new", "office.ppt_save", "office.word_new", "office.word_save", "office.excel_new",
    "office.excel_save")}}


def _runner(home, request, **settings) -> SkillRunner:
    r = SkillRunner(settings=_settings(**settings), home=home, registry=SKILLS)
    r.drafts = DraftTracker(request)
    return r


def _call(r: SkillRunner, name: str, args: dict) -> dict:
    async def yes(_request):
        return True

    return asyncio.run(r.call(name, args, mode="background", confirm=yes))


def _resolve(home, job, raw, **kw):
    token = save_place.JOB.set(job)
    try:
        return save_place.resolve(SkillContext(settings=_settings(), home=home), raw, settings=_settings(), **kw)
    finally:
        save_place.JOB.reset(token)


# =========================================================================== the words


@pytest.mark.parametrize("words", [
    REQUEST, "save it in the Voxling demo folder in my Documents", "save it in Documents in the Voxling demo folder",
    r"save it in Documents\Voxling demo and open it", "save it to Documents/Voxling demo.",
    r"save it as Documents\Voxling demo\cars.pptx", "save it in the Voxling demo subfolder of Documents",
])
def test_a_folder_in_a_known_folder_is_one_place(words):
    assert understand(words) == [DEMO]


@pytest.mark.parametrize("words, name", [
    ("احفظه في المستندات، مجلد العمل", "العمل"), ("guárdalo en mis documentos, carpeta Trabajo", "Trabajo"),
    ("guárdalo en la carpeta Trabajo de mis documentos", "Trabajo"),
    ("enregistre-le dans mes documents, dossier Travail", "Travail"),
    ("enregistre-le dans le dossier Travail dans mes documents", "Travail"),
    ("bewaar het in mijn documenten, map Werk", "Werk"),
])
def test_one_place_in_every_language(words, name):
    assert understand(words) == [Place("named", name, inside="Documents")]


def test_two_places_stay_two():
    assert understand("take the notes from the Cats folder on the desktop and save a deck in my documents") == [
        Place("known", "Documents"), Place("known", "Desktop"), Place("named", "Cats")]
    assert understand("save it in my documents and the Work folder") == [Place("known", "Documents"), Place("named", "Work")]
    assert understand("save it in pictures/photos") == [Place("known", "Pictures")]
    assert understand(r"summarize Documents\Work\report.docx") == []


@pytest.mark.parametrize("words, known", [
    ("try again and save them in my Downloads folder this time", "Downloads"),
    ("make six documents in my Documents folder with a summary each", "Documents"),
    ("zet het in mijn documenten map deze keer", "Documents"),
    ("save them on my desktop in a separate folder", "Desktop"),
    ("guárdalo en el escritorio en una carpeta nueva", "Desktop"),
])
def test_words_after_a_folder_that_are_no_name(words, known):
    places = understand(words)
    assert places[0] == Place("known", known) and not any(p.inside for p in places)


DOWNLOADS, IN = Place("known", "Downloads"), "Documents"
AFTER = {
    "en": (["this time", "instead", "again", "please", "now", "this time please"], [
        ("save it in my Downloads folder {}", DOWNLOADS), ("save it in my Documents, Work folder {}", "Work"),
        ("save it in my documents in the folder Work {}", "Work"), (r"save it in Documents\Work {}", "Work"),
        (r"save it in D:\Work {}", Place("path", r"D:\Work"))]),
    "es": (["esta vez", "en su lugar", "otra vez", "por favor", "ahora"], [
        ("guárdalo en la carpeta de descargas {}", DOWNLOADS), ("guárdalo en mis documentos, carpeta Trabajo {}", "Trabajo")]),
    "fr": (["cette fois", "à la place", "encore", "s'il te plaît", "maintenant"], [
        ("enregistre-le dans le dossier téléchargements {}", DOWNLOADS),
        ("enregistre-le dans mes documents, dossier Travail {}", "Travail")]),
    "nl": (["deze keer", "in plaats daarvan", "opnieuw", "alsjeblieft", "nu"], [
        ("zet het in de map downloads {}", DOWNLOADS), ("zet het in mijn downloads map {}", DOWNLOADS),
        ("zet het in mijn documenten, map Werk {}", "Werk")]),
    "ar": (["هذه المرة", "بدلا من ذلك", "مرة أخرى", "من فضلك", "الآن"], [
        ("احفظه في مجلد التنزيلات {}", DOWNLOADS), ("احفظه في المستندات، مجلد العمل {}", "العمل")]),
}


@pytest.mark.parametrize("words, place", [
    (sentence.format(after), Place("named", place, inside=IN) if isinstance(place, str) else place)
    for afters, sentences in AFTER.values() for sentence, place in sentences for after in afters])
def test_words_said_after_a_place_are_no_part_of_its_name(words, place):
    assert understand(words) == [place]
    assert understand(f"{words}, and open it") == [place]
    assert later_place(words) == place


def test_an_answer_and_a_later_line_name_it_too():
    assert answer_of("in my Documents, Voxling demo folder") == DEMO
    assert later_place("put them in my Documents, Voxling demo folder") == DEMO


# =========================================================================== the folder


def test_the_folder_is_the_one_in_documents_not_another_of_that_name(home):
    (home / "Desktop" / "Voxling demo").mkdir()
    assert _resolve(home, SaveJob(REQUEST), "", folder_only=True) == home / "Documents" / "Voxling demo"


def test_a_folder_that_is_not_there_is_asked_about_never_its_parent(home):
    job = SaveJob("make pictures and save them in my Documents, Charts folder")
    with pytest.raises(NeedPlace) as asked:
        _resolve(home, job, "", folder_only=True)
    assert "Charts" in asked.value.question
    # the call names it in full: that folder, not Documents
    assert _resolve(home, SaveJob(job.request), str(home / "Documents" / "Charts" / "a.pptx")).parent.name == "Charts"


@pytest.mark.parametrize("raw", ["", "Documents", "Documents/Voxling demo", "Desktop/Charts"])
def test_a_missing_folder_is_never_swapped_for_another(home, raw):
    """Another place in the request, or another folder in the call, does not stand in for it."""
    (home / "Desktop" / "Charts").mkdir()
    job = SaveJob("use the pictures on my desktop and save a deck in my Documents, Charts folder")
    with pytest.raises(NeedPlace):
        _resolve(home, job, raw, folder_only=True)
    assert job.folder is None and job.hear("in my downloads")  # the answer decides
    assert _resolve(home, job, raw, folder_only=True) == home / "Downloads"


@pytest.mark.parametrize("words", [
    "save it in Documents in Voxling demo",  # no word for a folder: read as Documents alone
    "save it in my documents, the Voxling demo one",
])
def test_a_path_the_words_name_is_used_as_given_whatever_was_settled_first(home, words):
    demo = home / "Documents" / "Voxling demo"
    job = SaveJob(words)
    _resolve(home, job, "", folder_only=True)
    assert _resolve(home, job, str(demo / "cars.pptx")) == demo / "cars.pptx"
    assert _resolve(home, SaveJob(words), str(demo / "cars.pptx")) == demo / "cars.pptx"


def test_a_polite_word_is_no_part_of_the_name(home):
    (home / "Documents" / "Trabajo").mkdir()
    job = SaveJob("guárdalo en mis documentos, carpeta Trabajo por favor")
    assert _resolve(home, job, "", folder_only=True) == home / "Documents" / "Trabajo"


def test_a_folder_said_by_half_its_name_is_the_one_the_call_found(home):
    demo = home / "Documents" / "Voxling demo"
    assert _resolve(home, SaveJob("save it in my Documents, demo folder"), str(demo / "a.pptx")) == demo / "a.pptx"


def test_two_named_places_each_get_their_file(home):
    job = SaveJob("save the pictures in my pictures and the deck in my documents")
    assert _resolve(home, job, str(home / "Pictures" / "a.png")).parent == home / "Pictures"
    assert _resolve(home, job, str(home / "Documents" / "a.pptx")).parent == home / "Documents"


def test_a_folder_the_user_did_not_name_still_never_wins(home):
    """The model's own idea of a place is not the user's: on the desktop means the desktop."""
    job = SaveJob("make a deck and save it on the desktop")
    assert _resolve(home, job, str(home / "Documents" / "Voxling demo" / "a.pptx")) == home / "Desktop" / "a.pptx"
    (home / "Documents" / "Voxling").mkdir()
    job = SaveJob("make a deck and save it in my documents")
    assert _resolve(home, job, str(home / "Documents" / "Voxling" / "a.pptx")) == home / "Documents" / "a.pptx"


def test_a_place_said_later_wins_over_the_request(home):
    job = SaveJob("make a deck and save it on the desktop")
    _resolve(home, job, "a.pptx")
    job.go_on("put it in my Documents, Voxling demo folder")
    assert _resolve(home, job, str(home / "Desktop" / "b.pptx")) == home / "Documents" / "Voxling demo" / "b.pptx"


# =========================================================================== the skills


@pytest.mark.parametrize("ask", [True, False])
def test_pictures_first_then_the_deck_saves_where_asked(home, com, ask):
    demo = home / "Documents" / "Voxling demo"
    r = _runner(home, REQUEST, save_ask=ask)
    made = _call(r, "images.generate", {"prompts": ["a car", "a charger"]})
    assert made["ok"], made
    assert _call(r, "office.ppt_new", {"slides": [{"title": "Electric cars"}, {"title": "Why"}]})["ok"]
    out = _call(r, "office.ppt_save", {"path": str(demo / "Electric cars with pictures.pptx")})
    assert out["ok"] and out["verified"] is True, out
    assert out["data"]["path"] == out["data"]["saved_to"] == str(demo / "Electric cars with pictures.pptx")
    assert "asked_path" not in out["data"]
    assert (demo / "Electric cars with pictures.pptx").is_file()
    assert not list((home / "Documents").glob("*.p*")), "nothing beside the folder"


@pytest.mark.parametrize("new, args, save, name", [
    ("office.word_new", {"text": "Notes"}, "office.word_save", "Notes.docx"),
    ("office.excel_new", {"generate": "sales"}, "office.excel_save", "Notes.xlsx"),
])
def test_word_and_excel_save_where_asked_too(home, com, new, args, save, name):
    demo = home / "Documents" / "Voxling demo"
    r = _runner(home, "make pictures and notes, save them in Documents in Voxling demo")
    assert _call(r, "images.generate", {"prompts": ["a"]})["ok"]  # settles on Documents
    assert _call(r, new, args)["ok"]
    out = _call(r, save, {"path": str(demo / name)})
    assert out["ok"] and out["data"]["path"] == str(demo / name) and (demo / name).is_file(), out


def test_a_save_elsewhere_says_so_in_the_result(home):
    r = _runner(home, "write a poem and save it on the desktop")
    asked = home / "Documents" / "Voxling demo" / "poem.txt"
    out = _call(r, "files.write", {"path": str(asked), "text": "roses"})
    assert out["ok"] and out["data"]["saved_to"] == str(home / "Desktop" / "poem.txt")
    assert out["data"]["asked_path"] == str(asked) and str(asked) in out["summary"]


# =========================================================================== the closing sentence


def test_the_whole_request_ends_in_the_folder_asked_for(home, com):
    path = str(home / "Documents" / "Voxling demo" / "Electric cars with pictures.pptx").replace("\\", "\\\\")
    said = r"Saved it as Electric cars with pictures.pptx in Documents\Voxling demo."
    brain, *_rest = make([['do images.generate {"prompts": ["a car", "a charger"]}'],
                          ['do office.ppt_new {"slides": [{"title": "Electric cars"}]}',
                           f'do office.ppt_save {{"path": "{path}"}}', f'done "{said}"']], skills=SKILLS)
    brain.skills.home = home
    out = run(brain.run(REQUEST, "background"))
    assert out.state == "done" and out.checked and out.summary == said
    assert (home / "Documents" / "Voxling demo" / "Electric cars with pictures.pptx").is_file()


def test_a_sentence_written_before_the_result_is_put_right(home):
    """The model writes the save and the done in one reply; the file goes to the desktop, as the user said."""
    asked = home / "Documents" / "Voxling demo" / "poem.txt"
    brain, _c, _s, _e, _i, ev, _p, _k = make([[
        f'do files.write {{"path": "{str(asked)}", "text": "roses"}}'.replace("\\", "\\\\"),
        r'done "Wrote the poem and saved it in Documents\Voxling demo."']], skills=SKILLS)
    brain.skills.home = home
    out = run(brain.run("write a poem and save it on the desktop", "background"))
    assert (home / "Desktop" / "poem.txt").is_file() and not asked.exists()
    assert out.summary == (r"Wrote the poem and saved it in Desktop. It was saved in Desktop, not in "
                           r"Documents\Voxling demo.")
    assert out.summary in ev.said
    receipt = " ".join(c["text"] for c in out.receipt["changed"])
    assert "Desktop" in receipt and "Voxling demo" not in receipt


def test_true_place_words():
    home = r"C:\Users\someone"
    asked, where = home + r"\Documents\Voxling demo\cars.pptx", home + r"\Documents\cars.pptx"
    moved = [(asked, where)]
    note = r"It was saved in Documents, not in Documents\Voxling demo."
    assert true_place(r"Saved it in Documents\Voxling demo and opened it.", moved, home) == \
        f"Saved it in Documents and opened it. {note}"
    assert true_place(f"It is {asked}.", moved, home) == rf"It is Documents\cars.pptx. {note}"
    assert true_place("It is in your Voxling demo folder in Documents.", moved, home).endswith(note)
    assert true_place("Saved it in Documents.", moved, home) == "Saved it in Documents."
    assert true_place("Made the deck.", moved, home) == "Made the deck."
    assert true_place(r"Saved it in Documents\Voxling demo.", [], home) == r"Saved it in Documents\Voxling demo."
    renamed = [(home + r"\Desktop\cars.pptx", home + r"\Desktop\cars (2).pptx")]
    assert true_place("Saved it as cars.pptx.", renamed, home) == \
        "Saved it as cars.pptx. It was saved as cars (2).pptx in Desktop."
    assert true_place("Saved it as cars (2).pptx.", renamed, home) == "Saved it as cars (2).pptx."


def test_a_later_save_in_the_folder_asked_for_settles_it():
    moved: list[tuple[str, str]] = []
    a, b = r"D:\Work\Demo\a.txt", r"D:\Work\a.txt"
    save_place.note_place(moved, {"ok": True, "data": {"saved_to": b, "asked_path": a}})
    assert moved == [(a, b)]
    save_place.note_place(moved, {"ok": False, "data": {"saved_to": a}})
    assert moved == [(a, b)]
    save_place.note_place(moved, {"ok": True, "data": {"saved_to": a}})
    assert moved == []


def test_the_live_job_says_the_true_place_too():
    from tests.test_live_job_worker import TOOL_SPECS, ScriptModel, _skill, call, job_worker

    asked, where = r"D:\Work\Demo\a.txt", r"D:\Work\a.txt"

    async def step(name, args):
        return {"ok": True, "status": "done", "verified": True, "summary": "Saved.",
                "data": {"path": where, "saved_to": where, "asked_path": asked}}

    model = ScriptModel([[call("files.write", path=asked), call(job_worker.FINISH, ok=True, summary=f"Saved it: {asked}.")]])
    worker = job_worker.JobWorker(model, system="", tools=TOOL_SPECS, step=step,
                                  skills={"files.write": _skill("files.write", SkillResult(True, "x"))})
    out = asyncio.run(worker.run("save a note"))
    assert out.summary == r"Saved it: D:\Work\a.txt. It was saved in D:\Work, not in D:\Work\Demo."
