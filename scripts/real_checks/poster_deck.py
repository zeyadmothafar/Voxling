"""A check of poster slides with the REAL image service and a REAL PowerPoint: three slides whose pictures carry
their words.

    python scripts/real_checks/poster_deck.py                              says what it would do, and touches nothing
    python scripts/real_checks/poster_deck.py --real --out r.json          does it, in English (about a minute)
    python scripts/real_checks/poster_deck.py --real --arabic --out r.json the same with Arabic words

IT SPENDS IMAGE CREDIT: three pictures are made with the key saved on this PC (a Voxling key's monthly pictures, or
the paid credit of a key of one's own). Run it only when the user has said so. ``--pictures FOLDER`` uses three
picture files that are there already and makes none: then nothing is spent and no key is read.

No voice and no Gemini Live: the skills are called as the app calls them (``SkillRunner.call``), with the user's
request as made-up words about a made-up topic (lighthouses), and with NO layout in the arguments: the words alone
("... with the text as part of the picture") must make poster slides. Step by step:

    pictures   images.generate, three descriptions in one call. Not asked where to save; all three at the same time;
               the time it took is written down
    deck       office.ppt_new with a title and short points per slide and the three pictures
    posters    each picture file on a slide is read: it records exactly the slide's words, and the letters are found
               in its pixels (``skills.poster.verify``)
    slides     PowerPoint is asked: one picture covers each slide to every edge in the slide's own shape, no text box
               is visible, the words are in the picture's alt text and in the notes
    drawn      each slide is exported by PowerPoint as a picture, and the letters are looked for in THAT picture: what
               a person sees on the slide
    close      the presentation is closed WITHOUT saving and that PowerPoint is quit

Limits, and how they are kept:
- The user's own PowerPoint is never touched. The check starts an invisible PowerPoint of its own
  (``office.RealCom(private=True)``) and quits it at the end. When PowerPoint is already open it stops before doing
  anything (Windows would hand back the user's own), and before any picture is made, so nothing is spent for nothing.
- Everything is written in one temporary folder made for this run: the pictures, the posters, the exported slides and
  a throwaway ``VOXLING_HOME`` (the app's settings, logs and history are neither read nor written). The folder is
  deleted at the end; ``--keep`` leaves it and names it, to look at the pictures.
- Nothing is saved anywhere else, nothing is sent to anyone, and no file of the user's is opened.
- The only thing read from the user's own data is the saved image key (Windows Credential Manager), by the skill, as the
  app reads it. It is never printed or written down.

The result is a JSON file (or printed): each step's state and seconds, and numbers (sizes, counts of letter pixels,
contrast). The only words in it are this check's own made-up ones.

Exit code: 0 every step came out; 1 a step did not; 2 PowerPoint was already open, or there is no key, and nothing was
done. Never collected by pytest. ``tests/test_deck_pictures.py`` and ``tests/test_poster.py`` test the same on a fake
PowerPoint and a fake image service.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

ENGLISH = {
    "request": ("Make a three slide presentation about lighthouses. Every slide has a picture that takes the whole "
                "slide, with the text as part of the picture."),
    "slides": [{"title": "Lighthouses", "bullets": ["Lights for ships at night", "Built on rocks and capes"]},
               {"title": "How the light works", "bullets": ["A lamp in the middle", "A lens that turns", "Seen from far away"]},
               {"title": "Thank you"}],
}
ARABIC = {
    "request": "اعمل عرضا من ثلاث شرائح عن المنارات. في كل شريحة صورة تأخذ الشريحة كاملة، والنص يكون من ضمن الصورة.",
    "slides": [{"title": "المنارات", "bullets": ["أضواء للسفن في الليل", "تبنى على الصخور والرؤوس"]},
               {"title": "كيف يعمل الضوء", "bullets": ["مصباح في الوسط", "عدسة تدور", "يرى من بعيد"]},
               {"title": "شكرا لكم"}],
}
SCENES = ["a tall white lighthouse on a rocky cape at dusk, waves below",
          "the glass lamp room at the top of a lighthouse, glowing warm light",
          "a small boat sailing home towards a distant lighthouse at sunrise"]


class Report:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []

    def add(self, name: str, ok: bool, seconds: float, **facts: Any) -> bool:
        self.steps.append({"step": name, "ok": bool(ok), "seconds": round(seconds, 2), **facts})
        print(f"  {'ok ' if ok else 'NOT'}  {name:9} {seconds:6.1f} s  {json.dumps(facts, ensure_ascii=False) if facts else ''}")
        return ok


async def approve(_request: dict[str, Any]) -> bool:
    return True  # --real is the yes to spending image credit: said in the header and in what is printed first


def _inspect(app: Any, exports: Path) -> list[dict[str, Any]]:
    """On PowerPoint's own thread: what each slide of the check's presentation is, and a picture of it."""
    from voxling.skills import office

    pres = app.Presentations.Item(1)
    width, height = float(pres.PageSetup.SlideWidth), float(pres.PageSetup.SlideHeight)
    out = []
    for number in range(1, int(pres.Slides.Count) + 1):
        slide = pres.Slides.Item(number)
        shapes = list(slide.Shapes)
        pictures = [s for s in shapes if s.Type in (office._MSO_PICTURE, office._MSO_LINKED_PICTURE)]
        texts = [s for s in shapes if s.HasTextFrame == office._MSO_TRUE]
        fact: dict[str, Any] = {"slide": number, "pictures": len(pictures),
                                "text_boxes_showing": sum(1 for s in texts if s.Visible != office._MSO_FALSE),
                                "text_boxes_hidden": sum(1 for s in texts if s.Visible == office._MSO_FALSE)}
        if pictures:
            p = pictures[0]
            fact.update(covers=not office._picture_covers(pres, p), stretched=office._picture_covers(pres, p) == "its picture is stretched",
                        left=round(float(p.Left), 1), top=round(float(p.Top), 1), wider=round(float(p.Width) - width, 1),
                        taller=round(float(p.Height) - height, 1), alt=str(p.AlternativeText or ""),
                        key_only=not any(c in office._tag(p, office._TAG_KEY) for c in "\\/:"))
        notes = office._notes_range(slide)
        fact["notes"] = str(notes.Text or "") if notes is not None else ""
        target = exports / f"slide {number}.png"
        slide.Export(str(target), "PNG", 1920, round(1920 * height / width))
        fact["export"] = str(target)
        out.append(fact)
    return out


def _close(app: Any) -> int:
    """Close the check's presentation without saving. Returns how many presentations are left open."""
    pres = app.Presentations.Item(1)
    pres.Saved = -1  # msoTrue: nothing to ask about
    pres.Close()
    return int(app.Presentations.Count)


async def check(args: argparse.Namespace, home: Path, report: Report) -> int:
    from PySide6.QtGui import QGuiApplication

    from voxling.skills import office, poster
    from voxling.skills.base import REGISTRY, load_all
    from voxling.skills.poster import Words
    from voxling.skills.runner import DraftTracker, SkillRunner

    qt = QGuiApplication.instance() or QGuiApplication(["voxling-poster-check", "-platform", "offscreen"])  # noqa: F841
    load_all()  # the skills register themselves when their modules are imported
    said = ARABIC if args.arabic else ENGLISH
    for name in ("Desktop", "Documents", "Pictures"):
        (home / name).mkdir(parents=True, exist_ok=True)
    if office.process_running(office._IMAGES[office.POWERPOINT]):
        print("PowerPoint is open. Close it and run this again: the check only works in a PowerPoint of its own.")
        return 2
    secrets = None
    if not args.pictures:
        from voxling.brain.providers.base import read_key
        from voxling.win.credentials import CredentialStore

        secrets = CredentialStore()
        if not any(read_key(secrets, name) for name in ("gemini", "openai")):
            print("No image key is saved on this PC, so no picture can be made.")
            return 2
    settings = SimpleNamespace(provider="", confirmations=False, save_ask=True, save_folder=str(home / "Documents" / "Voxling"),
                               memory_enabled=False)
    runner = SkillRunner(settings, secrets, home=home, registry=REGISTRY)
    runner.drafts = DraftTracker(said["request"])
    layer = office.RealCom(private=True)
    previous = office.use_com_layer(layer)
    good = True
    try:
        # ---- pictures
        started = time.perf_counter()
        if args.pictures:
            files = sorted(p for p in Path(args.pictures).iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg"))[:3]
            paths = [str(shutil.copy2(p, home / "Documents" / f"picture {i + 1}{p.suffix.lower()}")) for i, p in enumerate(files)]
            good &= report.add("pictures", len(paths) == 3, time.perf_counter() - started, made=0, used=len(paths))
        else:
            out = await runner.call("images.generate", {"prompts": SCENES}, mode="background", confirm=approve)
            data = out.get("data") or {}
            paths = list(data.get("paths") or [])
            folder = home / "Documents" / "Voxling" / "Slide pictures"
            good &= report.add("pictures", bool(out.get("ok")) and len(paths) == 3, time.perf_counter() - started,
                               status=out.get("status"), made=len(paths), asked_where=out.get("status") == "asking",
                               for_deck=data.get("for_deck"), service_seconds=data.get("seconds"),
                               in_voxlings_folder=all(Path(p).parent == folder for p in paths),
                               sizes=[list(_size(p)) for p in paths])
        if len(paths) != 3:
            return 1
        # ---- deck: no image_layout is passed; the request's words decide
        started = time.perf_counter()
        slides = [{**slide, "image": path} for slide, path in zip(said["slides"], paths)]
        out = await runner.call("office.ppt_new", {"slides": slides}, mode="background", confirm=approve)
        data = out.get("data") or {}
        posters = [Path(p) for p in data.get("posters") or []]
        good &= report.add("deck", bool(out.get("ok")) and data.get("layouts") == {"1": "poster", "2": "poster", "3": "poster"},
                           time.perf_counter() - started, layouts=data.get("layouts"), read_back=out.get("verified"),
                           not_poster=sorted(data.get("not_poster") or {}))
        if not out.get("ok") or len(posters) != 3:
            return 1
        # ---- posters: the files
        started = time.perf_counter()
        words = [Words.of(s.get("title"), "", s.get("bullets", ())) for s in said["slides"]]
        files_ok, facts = True, []
        for path, want in zip(posters, words):
            holds, _seen = poster.verify(path, want)
            record = poster.read(path) or {}
            files_ok &= holds is True and poster.words_in(path) == want and bool(record.get("rtl")) == bool(args.arabic)
            facts.append({"in_pixels": holds, "words_match": poster.words_in(path) == want, "size": record.get("size"),
                          "where": record.get("zone"), "letters_at": record.get("scale"), "contrast": record.get("contrast"),
                          "letter_pixels": record.get("ink")})
        good &= report.add("posters", files_ok, time.perf_counter() - started, files=facts)
        # ---- slides: PowerPoint's own answer
        started = time.perf_counter()
        exports = home / "exports"
        exports.mkdir()
        seen = layer.call(lambda: _inspect(layer._owned[office.POWERPOINT], exports), 60.0)
        slides_ok = len(seen) == 3
        for fact, want in zip(seen, words):
            spoken = want.spoken()
            fact["alt_has_words"] = office._ppt_clean(fact.pop("alt", "")) == office._ppt_clean(spoken)
            fact["notes_have_words"] = office._ppt_clean(spoken) in office._ppt_clean(fact.pop("notes", ""))
            slides_ok &= (fact["pictures"] == 1 and fact.get("covers") is True and not fact.get("stretched")
                          and fact["text_boxes_showing"] == 0 and fact["alt_has_words"] and fact["notes_have_words"]
                          and fact.get("key_only") is True)
        good &= report.add("slides", slides_ok, time.perf_counter() - started,
                           slides=[{k: v for k, v in fact.items() if k != "export"} for fact in seen])
        # ---- drawn: the letters in what PowerPoint shows
        started = time.perf_counter()
        drawn = [poster.verify(path, want, shown=Path(fact["export"])) for path, want, fact in zip(posters, words, seen)]
        good &= report.add("drawn", all(holds is True for holds, _seen in drawn), time.perf_counter() - started,
                           slides=[holds for holds, _seen in drawn])
        return 0 if good else 1
    finally:
        started = time.perf_counter()
        left = None
        try:
            if layer._owned.get(office.POWERPOINT) is not None:
                left = layer.call(lambda: _close(layer._owned[office.POWERPOINT]), 20.0)
        except Exception as exc:  # noqa: BLE001 - told, and PowerPoint is still quit below
            print(f"  the presentation did not close by itself ({type(exc).__name__}); its PowerPoint is quit all the same")
        layer.shutdown()
        office.use_com_layer(previous)
        report.add("close", left in (0, None), time.perf_counter() - started, saved_anywhere=False)


def _size(path: str) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as image:
        return image.size


def main() -> int:
    parser = argparse.ArgumentParser(description="Poster slides with the real image service and a private PowerPoint.")
    parser.add_argument("--real", action="store_true", help="do it: makes three pictures (spends image credit)")
    parser.add_argument("--arabic", action="store_true", help="Arabic words, right to left")
    parser.add_argument("--pictures", help="a folder with three pictures to use; none is made and nothing is spent")
    parser.add_argument("--keep", action="store_true", help="leave the temporary folder, to look at the pictures")
    parser.add_argument("--out", help="write the result as JSON here")
    args = parser.parse_args()
    if not args.real:
        print(__doc__.split("Limits, and how they are kept:")[0].strip())
        print("\nNothing was done. Add --real to run it. It makes three pictures, which SPENDS IMAGE CREDIT "
              "(unless --pictures is given).")
        return 0
    print("Poster deck check: three pictures are made now, which spends image credit." if not args.pictures else
          "Poster deck check with pictures that are there already: nothing is spent.")
    home = Path(tempfile.mkdtemp(prefix="voxling-poster-check-"))
    os.environ.setdefault("VOXLING_HOME", str(home / "voxling-home"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    report, started, code = Report(), time.perf_counter(), 1
    try:
        code = asyncio.run(check(args, home, report))
    finally:
        result = {"check": "poster deck", "language": "ar" if args.arabic else "en", "exit": code,
                  "seconds": round(time.perf_counter() - started, 1), "steps": report.steps}
        if args.keep:
            result["folder"] = str(home)
            print(f"The pictures are kept in {home}")
        else:
            shutil.rmtree(home, ignore_errors=True)
        if args.out:
            Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{'ALL STEPS CAME OUT' if code == 0 else 'NOT ALL STEPS CAME OUT' if code == 1 else 'NOTHING WAS DONE'} "
              f"in {result['seconds']} s")
    return code


if __name__ == "__main__":
    sys.exit(main())
