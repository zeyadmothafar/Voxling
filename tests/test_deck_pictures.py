"""A deck's pictures and its words: beside the text, behind it, or with the words drawn into the picture.

30 Dec 2026: "a picture on every slide that takes the whole slide, with the text as part of the picture" became
full-screen pictures with ordinary slide text on top, after a question where to save the pictures and 42 s for five
of them. These tests cover the three layouts, the words really in the picture files, the user's wording in five
languages reaching the skills' arguments, the pictures' save place and the pictures being made at the same time.

Nothing real: a fake PowerPoint, a fake image service, made-up pictures in ``tmp_path``, Qt off screen.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from tests.test_skills_images import VOXLING_KEY, approve, encode
from tests.test_skills_office import FakePptPicture, FakePptShapes, _normalized, com, ctx, run  # noqa: F401
from voxling.brain import prompt
from voxling.core import save_place
from voxling.skills import deck_wishes, end_state, images, office, poster
from voxling.skills.base import REGISTRY
from voxling.skills.poster import Words
from voxling.skills.runner import DraftTracker, SkillRunner

TEA = [{"title": "Tea around the world", "bullets": ["Grown on high slopes", "Picked by hand"]},
       {"title": "From leaf to cup", "bullets": ["Dried and rolled", "Sorted by size", "Packed in tins"]},
       {"title": "Thank you"}]
SHAY = [{"title": "رحلة الشاي", "bullets": ["يزرع في الجبال", "يقطف باليد"]},
        {"title": "من الورقة إلى الكوب", "bullets": ["يجفف ويلف", "يعبأ في علب"]},
        {"title": "شكرا لكم"}]


@pytest.fixture(scope="module", autouse=True)
def qt():
    yield QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])


@pytest.fixture(autouse=True)
def real_sizes(monkeypatch):
    """The fake PowerPoint gives each picture its file's own size, as the real one does."""
    monkeypatch.setattr(FakePptShapes, "picture_size", None)


class CropPicture(FakePptPicture):
    """A picture that can be cropped, as PowerPoint's can: crops are in the points of its own size."""

    def __init__(self, width, height):
        super().__init__(width, height)
        self.natural = (width, height)
        self.PictureFormat = SimpleNamespace(CropLeft=0.0, CropRight=0.0, CropTop=0.0, CropBottom=0.0)

    def ScaleHeight(self, factor, _original):
        self.Height = self.natural[1] * factor

    def ScaleWidth(self, factor, _original):
        self._width = self.natural[0] * factor


@pytest.fixture
def cropping(monkeypatch):
    monkeypatch.setattr(FakePptShapes, "picture_class", CropPicture)


def photos(tmp_path: Path, *names: str, size=(1024, 1024)) -> list[str]:
    """Made-up photos with no white in them, in the test's Documents."""
    for i, name in enumerate(names):
        ramp = np.linspace(30, 120, size[0], dtype=np.uint8)
        rows = np.tile(ramp, (size[1], 1))
        Image.fromarray(np.dstack([rows, rows // 2 + 20 * i, 140 - rows // 2]), "RGB").save(tmp_path / "Documents" / name)
    return list(names)


def with_pictures(slides: list[dict], pictures: list[str], **each) -> list[dict]:
    return [{**slide, "image": picture, **each} for slide, picture in zip(slides, pictures)]


def deck_of(com):  # noqa: F811
    return com.running[office.POWERPOINT].decks[-1]


def voxling_picture(slide):
    picture, = [s for s in slide.Shapes.items if s.Name == office._PP_IMAGE_NAME]
    return picture


def text_boxes(slide) -> list:
    return [s for s in slide.Shapes.items if s.HasTextFrame == office._MSO_TRUE]


def notes_of(slide) -> str:
    return slide.NotesPage.Shapes.items[1].TextFrame.TextRange.Text


def words_of(content: dict) -> Words:
    return Words.of(content.get("title"), content.get("subtitle"), content.get("bullets", ()))


def covers_exactly(deck, picture) -> bool:
    return (picture.Left, picture.Top, picture.Width, picture.Height) == pytest.approx(
        (0, 0, deck.PageSetup.SlideWidth, deck.PageSetup.SlideHeight), abs=0.5)


def assert_poster(deck, slide, content: dict, source: Path, rtl: bool) -> Path:
    """One slide is a poster: one picture that covers it, with exactly its words drawn into the picture file, and
    nothing else to see; the words kept for a screen reader and for a later change."""
    picture = voxling_picture(slide)
    words, shown = words_of(content), Path(picture.path)
    # The file on the slide is not the picture as it was given: it is that picture with the words in it.
    assert shown != source and shown.is_file() and source.is_file()
    assert poster.words_in(shown) == words and poster.read(shown)["rtl"] is rtl
    assert poster.verify(shown, words)[0] is True, "the letters are in the file's pixels"
    with Image.open(shown) as image:
        assert image.width / image.height == pytest.approx(16 / 9, abs=0.002)  # the slide's own shape: nothing to crop
    assert covers_exactly(deck, picture) and picture.Width / picture.Height == pytest.approx(16 / 9, abs=0.002)
    assert len([s for s in slide.Shapes.items if getattr(s, "Type", None) == 13]) == 1, "one picture covers the slide"
    # No text box shows; the slide's own title and text are still there, hidden.
    boxes = text_boxes(slide)
    assert boxes and all(box.Visible == office._MSO_FALSE for box in boxes)
    assert boxes[0].TextFrame.TextRange.Text == content["title"]
    assert all(box.Fill.Visible == office._MSO_FALSE for box in boxes), "no dark band left behind"
    # Screen readers and the end-of-job check find the words: alt text and notes.
    assert picture.AlternativeText == words.spoken() and picture.AlternativeText.split("\n") == words.all()
    assert notes_of(slide).split("\r") == words.all()
    return shown


# =========================================================================== the three layouts


@pytest.mark.parametrize("slides, rtl", [(TEA, False), (SHAY, True)], ids=["english", "arabic"])
def test_poster_slides_carry_their_words_in_the_picture_and_show_no_text_box(com, ctx, tmp_path, slides, rtl):  # noqa: F811
    names = photos(tmp_path, "a.png", "b.png", "c.png")
    before = [(tmp_path / "Documents" / n).read_bytes() for n in names]
    r = run("office.ppt_new", ctx, slides=with_pictures(slides, names), image_layout="poster", **({"rtl": True} if rtl else {}))
    assert r.ok and r.verified is True, (r.summary, r.seen)
    deck = deck_of(com)
    assert r.data["layouts"] == {"1": "poster", "2": "poster", "3": "poster"} and "not_poster" not in r.data
    made = [assert_poster(deck, slide, content, tmp_path / "Documents" / name, rtl)
            for slide, content, name in zip(deck.slides, slides, names)]
    assert r.data["posters"] == [str(p) for p in made] and len(set(made)) == 3
    assert all(p.parent == tmp_path / "Documents" for p in made), "beside the pictures they were made from"
    assert [(tmp_path / "Documents" / n).read_bytes() for n in names] == before, "the pictures given are not changed"
    assert "carries the slide's words, drawn into the picture file itself" in r.summary and "no text box shows" in r.summary
    assert "carries its words; no text box shows" in r.seen
    # The deck keeps a short key for each picture, never a path with the user's name in it.
    for slide in deck.slides:
        tags = voxling_picture(slide).Tags.values
        assert tags["VOXLINGLAYOUT"] == "poster" and len(tags["VOXLINGPICTURE"]) == 16
        assert not any(str(tmp_path) in v or "\\" in v or "/" in v for v in tags.values())
        assert set(slide.Tags.values) == {"VOXLINGNOTES"} and str(tmp_path) not in slide.Tags.values["VOXLINGNOTES"]


def test_a_full_picture_covers_the_slide_behind_real_text_cropped_never_stretched(com, ctx, tmp_path, cropping):  # noqa: F811
    names = photos(tmp_path, "square.png", "tall.png", size=(1024, 1024))
    Image.new("RGB", (900, 1600), (40, 80, 60)).save(tmp_path / "Documents" / "tall.png")
    r = run("office.ppt_new", ctx, slides=with_pictures(TEA[:2], names), image_layout="full")
    assert r.ok and r.verified is True, (r.summary, r.seen)
    deck = deck_of(com)
    assert r.data["layouts"] == {"1": "full", "2": "full"} and "posters" not in r.data
    for slide, content, name in zip(deck.slides, TEA, names):
        picture = voxling_picture(slide)
        assert Path(picture.path) == tmp_path / "Documents" / name, "the picture as it was given: no words drawn in"
        assert covers_exactly(deck, picture), "to every edge: no bars beside, above or under it"
        crop, (w, h) = picture.PictureFormat, picture.natural
        kept = (w - crop.CropLeft - crop.CropRight) / (h - crop.CropTop - crop.CropBottom)
        assert kept == pytest.approx(picture.Width / picture.Height, rel=0.001) == pytest.approx(16 / 9, rel=0.001), \
            "what shows has the slide's shape: cropped, not stretched"
        assert crop.CropLeft == crop.CropRight and crop.CropTop == crop.CropBottom and min(crop.CropTop, crop.CropLeft) == 0
        # Real slide text over it, readable on dark see-through bands.
        boxes = text_boxes(slide)
        assert all(box.Visible == office._MSO_TRUE for box in boxes)
        assert boxes[0].TextFrame.TextRange.Text == content["title"] and boxes[0].Fill.Visible == office._MSO_TRUE
        assert boxes[0].TextFrame.TextRange.Font.Color.RGB == 0xFFFFFF and picture.AlternativeText == content["title"]
    assert "fills the slide behind the slide's text" in r.summary and "drawn into" not in r.summary


@pytest.mark.parametrize("layout", [None, "beside", "auto"])
def test_without_a_word_about_it_the_picture_stays_beside_the_text(com, ctx, tmp_path, layout):  # noqa: F811
    names = photos(tmp_path, "a.png", "b.png")
    r = run("office.ppt_new", ctx, slides=with_pictures(TEA[:2], names), **({"image_layout": layout} if layout else {}))
    assert r.ok and r.verified is True, (r.summary, r.seen)
    assert r.summary == "Created Presentation1 in PowerPoint with 2 slides and 2 pictures."
    deck = deck_of(com)
    assert r.data["layouts"] == {"1": "beside", "2": "beside"}
    for slide, name in zip(deck.slides, names):
        picture = voxling_picture(slide)
        assert Path(picture.path) == tmp_path / "Documents" / name and picture.Width / picture.Height == pytest.approx(1)
        assert picture.Width < 600 and 0 <= picture.Left and picture.Left + picture.Width <= 960
        for box in text_boxes(slide):
            assert box.Visible == office._MSO_TRUE and box.Fill.Visible == office._MSO_FALSE
            assert not (box.Left < picture.Left + picture.Width and picture.Left < box.Left + box.Width
                        and box.Top < picture.Top + picture.Height and picture.Top < box.Top + box.Height)


def test_one_slide_can_have_its_own_layout(com, ctx, tmp_path):  # noqa: F811
    names = photos(tmp_path, "a.png", "b.png", "c.png")
    slides = with_pictures(TEA, names)
    slides[0]["image_layout"], slides[1]["image_layout"] = "poster", "full"
    r = run("office.ppt_new", ctx, slides=slides)
    assert r.ok and r.data["layouts"] == {"1": "poster", "2": "full", "3": "beside"}, r.summary
    assert "On slide 1 the picture fills the slide and carries" in r.summary and "On slide 2 the picture fills" in r.summary


# =========================================================================== strict: a poster is one, or the call says so


def test_too_many_words_for_a_picture_are_refused_before_powerpoint_is_touched(com, ctx, tmp_path):  # noqa: F811
    names = photos(tmp_path, "a.png", "b.png")
    essay = {"title": "Tea", "bullets": ["A sentence that goes on and on about tea and its many kinds and makers " * 3] * 9}
    r = run("office.ppt_new", ctx, slides=with_pictures([TEA[0], essay], names), image_layout="poster")
    assert not r.ok and "Slide 2 has too many words to draw inside its picture" in r.summary
    assert com.calls == 0 and not list((tmp_path / "Documents").glob("b - poster*"))


def test_a_poster_that_shows_a_text_box_or_lost_its_words_fails_the_check(com, ctx, tmp_path):  # noqa: F811
    names = photos(tmp_path, "a.png")
    assert run("office.ppt_new", ctx, slides=with_pictures(TEA[:1], names), image_layout="poster").ok
    deck = deck_of(com)
    slide, content = deck.slides[0], {"title": TEA[0]["title"], "bullets": "\r".join(TEA[0]["bullets"]), "image_layout": "poster"}
    picture = voxling_picture(slide)
    assert office._slide_seen(slide, content, deck)[0] is True

    text_boxes(slide)[1].Visible = office._MSO_TRUE  # someone shows the body again
    holds, seen = office._slide_seen(slide, content, deck)
    assert holds is False and "still shows in a text box" in seen
    text_boxes(slide)[1].Visible = office._MSO_FALSE

    picture.AlternativeText = "A picture"
    assert office._slide_seen(slide, content, deck) == (False, "its picture's alt text does not have its words")
    picture.AlternativeText = words_of(TEA[0]).spoken()

    slide.NotesPage.Shapes.items[1].TextFrame.TextRange.Text = ""
    assert office._slide_seen(slide, content, deck) == (False, "its notes do not have its words")
    slide.NotesPage.Shapes.items[1].TextFrame.TextRange.Text = words_of(TEA[0]).spoken().replace("\n", "\r")

    picture.Width = 700  # no longer to the edges
    assert office._slide_seen(slide, content, deck) == (False, "its picture does not cover the whole slide")
    picture.Width = 960
    picture.Height = 400
    picture.Top = 70  # letterboxed
    assert office._slide_seen(slide, content, deck) == (False, "its picture does not cover the whole slide")
    picture.Height, picture.Top = 540, 0
    assert office._slide_seen(slide, content, deck)[0] is True

    # The file on the slide no longer carries the words (painted over, the record still on it).
    shown = Path(picture.path)
    with Image.open(shown) as image:
        info = poster.PngInfo()
        info.add_itxt(poster.RECORD, image.text[poster.RECORD])
        Image.new("RGB", image.size, (20, 40, 60)).save(shown, pnginfo=info)
    holds, seen = office._slide_seen(slide, content, deck)
    assert holds is False and "the words are not in its picture" in seen


def test_a_stretched_full_picture_fails_the_check(com, ctx, tmp_path, cropping):  # noqa: F811
    names = photos(tmp_path, "a.png")
    assert run("office.ppt_new", ctx, slides=with_pictures(TEA[:1], names), image_layout="full").ok
    deck = deck_of(com)
    slide, picture = deck.slides[0], voxling_picture(deck.slides[0])
    assert office._slide_seen(slide, {"image_layout": "full"}, deck)[0] is True
    crop = picture.PictureFormat
    crop.CropTop = crop.CropBottom = 0  # the whole square picture pressed into the wide slide
    assert office._slide_seen(slide, {"image_layout": "full"}, deck) == (False, "its picture is stretched")


# =========================================================================== changing a deck


def test_changing_a_poster_slides_words_draws_them_into_its_picture_again(com, ctx, tmp_path):  # noqa: F811
    names = photos(tmp_path, "a.png", "b.png")
    assert run("office.ppt_new", ctx, slides=with_pictures(TEA[:2], names), image_layout="poster").ok
    deck = deck_of(com)
    first = Path(voxling_picture(deck.slides[0]).path)
    untouched = voxling_picture(deck.slides[1])
    new = {"title": "Tea, everywhere", "bullets": ["From China", "To your kitchen"]}
    r = run("office.ppt_update", ctx, slides=[{"number": 1, **new}])
    assert r.ok and r.verified is True, (r.summary, r.seen)
    shown = assert_poster(deck, deck.slides[0], new, tmp_path / "Documents" / "a.png", False)
    assert shown != first and "Tea around the world" not in notes_of(deck.slides[0])
    assert voxling_picture(deck.slides[1]) is untouched and r.data["layouts"] == {"1": "poster", "2": "poster"}
    # The user's own notes are kept when the words change again.
    deck.slides[0].NotesPage.Shapes.items[1].TextFrame.TextRange.Text = "Say hello first.\r" + notes_of(deck.slides[0])
    assert run("office.ppt_update", ctx, slides=[{"number": 1, "title": "Tea, at home"}]).ok
    assert notes_of(deck.slides[0]).split("\r") == ["Say hello first.", "Tea, at home", "From China", "To your kitchen"]


def test_a_deck_goes_from_full_to_poster_to_beside_and_back_with_the_right_files(com, ctx, tmp_path):  # noqa: F811
    """What happened on 30 Dec 2026, put right in one call: full-screen pictures under real text become posters."""
    names = photos(tmp_path, "a.png", "b.png", "c.png")
    sources = [tmp_path / "Documents" / n for n in names]
    assert run("office.ppt_new", ctx, slides=with_pictures(TEA, names), image_layout="full").ok
    deck = deck_of(com)
    assert [Path(voxling_picture(s).path) for s in deck.slides] == sources

    r = run("office.ppt_update", ctx, image_layout="poster")
    assert r.ok and r.verified is True, (r.summary, r.seen)
    assert r.data["layouts"] == {"1": "poster", "2": "poster", "3": "poster"} and r.data["pictures_laid_out"] == [1, 2, 3]
    assert "full screen with the slide's words drawn into the picture" in r.summary
    for slide, content, source in zip(deck.slides, TEA, sources):
        assert_poster(deck, slide, content, source, False)

    again = run("office.ppt_update", ctx, image_layout="poster")  # nothing to do: said, not done twice
    assert [Path(voxling_picture(s).path).name for s in deck.slides] == [Path(p).name for p in r.data["posters"]]
    assert again.data["layouts"] == r.data["layouts"]

    r = run("office.ppt_update", ctx, image_layout="beside")
    assert r.ok and r.data["layouts"] == {"1": "beside", "2": "beside", "3": "beside"}, r.summary
    for slide, source in zip(deck.slides, sources):
        assert Path(voxling_picture(slide).path) == source, "the picture without the words again"
        assert all(box.Visible == office._MSO_TRUE for box in text_boxes(slide))
    assert "beside the text" in r.summary

    r = run("office.ppt_update", ctx, slides=[{"number": 2, "image_layout": "poster"}])
    assert r.ok and r.data["layouts"] == {"1": "beside", "2": "poster", "3": "beside"}
    assert_poster(deck, deck.slides[1], TEA[1], sources[1], False)
    r = run("office.ppt_update", ctx, image_layout="full")
    assert r.ok and r.data["layouts"] == {"1": "full", "2": "full", "3": "full"}
    assert [Path(voxling_picture(s).path) for s in deck.slides] == sources
    assert all(box.Visible == office._MSO_TRUE for s in deck.slides for box in text_boxes(s))


def test_a_picture_voxling_has_no_file_of_is_not_called_a_poster(com, ctx, tmp_path):  # noqa: F811
    names = photos(tmp_path, "a.png")
    assert run("office.ppt_new", ctx, slides=[*with_pictures(TEA[:1], names), TEA[1]], image_layout="full").ok
    deck = deck_of(com)
    own = FakePptPicture(800, 450)  # the user's own picture on slide 2
    own.Delete = lambda: deck.slides[1].Shapes.items.remove(own)
    deck.slides[1].Shapes.items.append(own)
    r = run("office.ppt_update", ctx, image_layout="poster")
    assert r.ok and r.verified is False, (r.summary, r.seen)
    assert r.data["layouts"] == {"1": "poster"} and list(r.data["not_poster"]) == ["2"]
    assert "Slide 2 is NOT a poster" in r.summary and own in deck.slides[1].Shapes.items
    assert all(box.Visible == office._MSO_TRUE for box in text_boxes(deck.slides[1])), "its text still shows"


def test_an_arabic_poster_follows_the_decks_direction_when_it_changes(com, ctx, tmp_path):  # noqa: F811
    names = photos(tmp_path, "a.png")
    assert run("office.ppt_new", ctx, slides=with_pictures(SHAY[:1], names), image_layout="poster").ok
    deck = deck_of(com)
    shown = Path(voxling_picture(deck.slides[0]).path)
    assert poster.read(shown)["rtl"] is True, "Arabic words run right to left without being told"
    assert run("office.ppt_update", ctx, slides=[{"number": 1, "title": "Tea", "bullets": ["Hot", "Iced"]}]).ok
    assert poster.read(Path(voxling_picture(deck.slides[0]).path))["rtl"] is False


def test_in_a_private_conversation_a_poster_is_made_and_nothing_is_noted_down(com, ctx, tmp_path, monkeypatch):  # noqa: F811
    from voxling.core import private

    monkeypatch.setattr(private, "active", lambda: True)
    names = photos(tmp_path, "a.png")
    r = run("office.ppt_new", ctx, slides=with_pictures(TEA[:1], names), image_layout="poster")
    assert r.ok and r.verified is True, (r.summary, r.seen)
    picture = voxling_picture(deck_of(com).slides[0])
    assert picture.Tags.values["VOXLINGPICTURE"] == "" and not poster._index_path().exists()
    assert poster.verify(Path(picture.path), words_of(TEA[0]))[0] is True


# =========================================================================== the user's wording reaches the arguments

POSTER_WORDS = [
    "Make a presentation about tea. A picture on every slide that takes the whole slide, with the text as part of the picture.",
    "make a deck about tea and put the text inside the pictures",
    "five slides about tea, the words baked into the images",
    "اعمل عرض عن الشاي، بكل سلايد صورة تاخد الشاشة كاملة، والتكست يكون من ضمن الصورة",
    "اعمل عرضا عن الشاي واكتب النص داخل الصور",
    "سوي برزنتيشن عن الشاي وخلي الكلام جزء من الصورة",
    "Haz una presentación sobre el té con el texto dentro de las imágenes",
    "Crea una presentación del té; quiero que el texto forme parte de la imagen",
    "Fais une présentation sur le thé avec le texte dans les images",
    "Crée un diaporama sur le thé, le texte doit faire partie de l'image",
    "Maak een presentatie over thee met de tekst in de afbeeldingen",
    "Maak een presentatie over thee, de tekst als onderdeel van de afbeelding",
]
FULL_WORDS = [
    "Make a presentation about tea where each picture fills the whole slide",
    "a deck about tea with full screen pictures",
    "اعمل عرض عن الشاي والصورة تغطي الشريحة كاملة",
    "اعمل عرض عن الشاي والصور ملء الشاشة",
    "Haz una presentación sobre el té y que la imagen ocupe toda la diapositiva",
    "Una presentación sobre el té con imágenes a pantalla completa",
    "Fais une présentation sur le thé où l'image occupe toute la diapositive",
    "Une présentation sur le thé avec des images en plein écran",
    "Maak een presentatie over thee waarin de afbeelding de hele dia vult",
    "Een presentatie over thee met schermvullende afbeeldingen",
]
BESIDE_WORDS = [
    "Make a presentation about tea with the picture next to the text",
    "اعمل عرض عن الشاي والصورة بجانب النص",
    "Haz una presentación sobre el té con la imagen al lado del texto",
    "Fais une présentation sur le thé avec l'image à côté du texte",
    "Maak een presentatie over thee met de afbeelding naast de tekst",
]
OPEN_WORDS = [
    "Make a presentation about tea with a picture on every slide",
    "اعمل عرض عن الشاي مع صورة في كل شريحة",
    "Haz una presentación sobre el té con una imagen en cada diapositiva",
    "Fais une présentation sur le thé avec une image sur chaque diapositive",
    "Maak een presentatie over thee met een afbeelding op elke dia",
    "make a deck about tea, and don't put the text inside the pictures",
    "translate the whole slide deck into French",
    "change the background colour of the presentation to dark blue",
]
WORDINGS = ([(w, "poster") for w in POSTER_WORDS] + [(w, "full") for w in FULL_WORDS]
            + [(w, "beside") for w in BESIDE_WORDS] + [(w, "") for w in OPEN_WORDS])


@pytest.mark.parametrize("said, layout", WORDINGS)
def test_the_layout_is_read_from_the_users_words_in_five_languages(said, layout):
    assert deck_wishes.layout(said) == layout
    args, put = deck_wishes.settle("office.ppt_new", {"slides": [{"title": "Tea", "image": "a.png"}]}, [said])
    assert args.get("image_layout", "") == layout and bool(put) == bool(layout)
    pictures, _put = deck_wishes.settle("images.generate", {"prompts": ["tea leaves"]}, [said])
    assert pictures.get("for_deck") == (layout or ("beside" if deck_wishes.about_deck_pictures(said) else None))


def test_the_newest_thing_said_counts_and_what_cannot_both_hold_is_left_to_the_model():
    assert deck_wishes.layout(["a deck about tea with full screen pictures", "no, put the picture beside the text"]) == "beside"
    assert deck_wishes.layout(["a deck with a picture that fills each slide", "and the text is part of the picture"]) == "poster"
    assert deck_wishes.layout("text inside the picture on slide one and the picture beside the text on slide two") == ""
    assert deck_wishes.layout(["put the text inside the pictures", "make the title bigger"]) == "poster"
    # The user's words win over what a model guessed, for the deck and for every slide of it.
    args, put = deck_wishes.settle("office.ppt_new", {"image_layout": "full", "slides": [
        {"title": "Tea", "image": "a.png", "image_layout": "full"}]}, [POSTER_WORDS[0]])
    assert args["image_layout"] == "poster" and "image_layout" not in args["slides"][0] and put == "image_layout poster"
    # A later change to the text alone leaves the pictures as they are; a new picture follows what was said.
    said = [POSTER_WORDS[1], "change the title of slide 2 to Green tea"]
    assert deck_wishes.settle("office.ppt_update", {"slides": [{"number": 2, "title": "Green tea"}]}, said)[1] == ""
    assert deck_wishes.settle("office.ppt_update", {"slides": [{"number": 2, "image": "b.png"}]}, said)[0]["image_layout"] == "poster"
    # A picture that is not for a deck is left alone, also after a deck was made.
    assert deck_wishes.settle("images.generate", {"prompt": "a fox"}, ["draw me a picture of a fox"])[1] == ""
    assert deck_wishes.settle("images.generate", {"prompt": "a fox"}, [POSTER_WORDS[1], "now a picture of a fox for my desktop"])[1] == ""


def _deck_runner(home: Path, said: str, **settings) -> SkillRunner:
    for name in ("Desktop", "Documents", "Pictures"):
        (home / name).mkdir(exist_ok=True)
    r = SkillRunner(SimpleNamespace(provider="gemini:chat", confirmations=False, save_ask=True,
                                    save_folder=str(home / "Documents" / "Voxling"), **settings),
                    secrets={"gemini": "mock-gemini-api-key", "openai": None}, home=home, registry=REGISTRY)
    r.drafts = DraftTracker(said)
    return r


@pytest.mark.parametrize("said", [POSTER_WORDS[0], POSTER_WORDS[3], POSTER_WORDS[6], POSTER_WORDS[8], POSTER_WORDS[10]],
                         ids=["en", "ar", "es", "fr", "nl"])
def test_through_the_job_worker_the_users_words_make_poster_slides(com, tmp_path, said):  # noqa: F811
    """The model passes no layout at all (or the wrong one): the words still decide."""
    r = _deck_runner(tmp_path, said)
    names = photos(tmp_path, "a.png", "b.png")
    slides = with_pictures(SHAY[:2] if "\u0600" < said[0] < "\u06ff" else TEA[:2], names)
    out = asyncio.run(r.call("office.ppt_new", {"slides": slides, "image_layout": "full"}, mode="background", confirm=approve))
    assert out["ok"] and out["data"]["layouts"] == {"1": "poster", "2": "poster"}, out
    deck = deck_of(com)
    for slide, content, name in zip(deck.slides, slides, names):
        assert_poster(deck, slide, content, tmp_path / "Documents" / name, "\u0600" < content["title"][0] < "\u06ff")


def test_the_models_own_layout_names_are_understood():
    for said in ("poster", "Poster", "text_in_image", "text-in-picture", "text inside image"):
        assert _normalized("office.ppt_new", slides=[{"title": "a"}], image_layout=said)["image_layout"] == "poster"
        assert _normalized("office.ppt_update", image_layout=said)["image_layout"] == "poster"
    assert _normalized("office.ppt_new", slides=[{"title": "a", "image_layout": "full-screen"}])["slides"][0]["image_layout"] == "full"
    assert _normalized("office.ppt_update", image_layout="next to text")["image_layout"] in ("beside", "auto")
    skill = REGISTRY["images.generate"]
    assert skill.normalize({"prompt": "x", "for_deck": "Text in image"})["for_deck"] == "poster"
    assert skill.normalize({"prompt": "x", "for_slides": True})["for_deck"] == "beside"
    assert "for_deck" not in skill.normalize({"prompt": "x", "for_deck": False})
    for name in ("office.ppt_new", "office.ppt_update"):
        layouts = REGISTRY[name].params["properties"]["image_layout"]
        assert {"beside", "full", "poster"} <= set(layouts["enum"]) and "poster" in layouts["description"]
        assert "poster" in REGISTRY[name].summary
    assert set(skill.params["properties"]["for_deck"]["enum"]) == {"poster", "full", "beside"}


def test_both_models_are_told_how_the_users_words_become_arguments():
    from voxling.brain.live import topics

    rules = prompt.DOCUMENT_WORKFLOW
    layout = next(line for line in rules.splitlines() if line.startswith("- Picture layout in decks"))
    assert '"poster"' in layout and '"full"' in layout and '"beside"' in layout and "in any language" in layout
    assert "inside" in layout and "draws that slide's title and bullets into the picture" in layout
    pictures = next(line for line in rules.splitlines() if line.startswith("- When the user wants generated pictures"))
    assert '"for_deck"' in pictures and "never ask where to save them" in pictures and "image_layout" in pictures
    starts = [start for start, _topics in topics._WORKFLOW_TOPICS]
    assert "Picture layout in decks" in starts and "When the user wants generated pictures" in starts


# =========================================================================== the pictures: no question, no words, all at once


class ImageService(httpx.AsyncBaseTransport):
    """An image service that takes ``delay`` seconds a picture and notes what it was asked."""

    def __init__(self, delay: float = 0.0, key: str = "mock-gemini-api-key") -> None:
        data = __import__("io").BytesIO()
        Image.new("RGB", (160, 90), (40, 70, 100)).save(data, "PNG")
        self.png, self.delay, self.key = data.getvalue(), delay, key
        self.bodies: list[dict] = []
        self.now = self.most = 0

    async def handle_async_request(self, request):
        assert request.headers["x-goog-api-key"] == self.key
        self.bodies.append(json.loads(request.content))
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(self.delay)
        self.now -= 1
        return httpx.Response(200, json={"status": "completed", "steps": [{"type": "model_output", "content": [
            {"type": "image", "mime_type": "image/png", "data": encode(self.png)}]}]})


@pytest.fixture
def service(monkeypatch):
    def install(fake: ImageService) -> ImageService:
        monkeypatch.setattr(images, "new_client", lambda: httpx.AsyncClient(transport=fake))
        return fake
    return install


SCENES = ["tea leaves on a hillside", "a hand picking tea", "a steaming cup of tea"]


def _generate(r: SkillRunner, **args):
    return asyncio.run(r.call("images.generate", {"prompts": SCENES, **args}, mode="background", confirm=approve))


def test_pictures_for_a_deck_are_saved_without_a_question_and_carry_no_words(tmp_path, service):
    fake = service(ImageService())
    r = _deck_runner(tmp_path, POSTER_WORDS[0])  # "ask where to save" is on, and the model passed no for_deck
    out = _generate(r)
    assert out["status"] == "done" and out["ok"], out
    folder = tmp_path / "Documents" / "Voxling" / save_place.SLIDE_PICTURES
    assert [Path(p).parent for p in out["data"]["paths"]] == [folder] * 3 and all(Path(p).is_file() for p in out["data"]["paths"])
    assert out["data"]["for_deck"] == "poster" and out["data"]["seconds"] >= 0
    # Slide-shaped, and the service is told to leave the words out and calm space for them.
    assert all("16:9" in json.dumps(body) for body in fake.bodies)
    asked = [body["input"] for body in fake.bodies]
    assert sorted(a.split(" Compose it")[0] for a in asked) == sorted(SCENES)
    assert all("no text at all" in a and "calm" in a for a in asked)
    assert 'image_layout":"poster"' in out["summary"] and "do not ask where" in out["summary"]
    assert r.drafts.save.folder is None, "the deck itself is still asked about, when it is saved"


def test_the_picture_files_themselves_are_asked_about_as_before(tmp_path, service):
    fake = service(ImageService())
    for said in ("Make me three pictures of tea",  # no deck: the old question
                 "Make a tea presentation with pictures, and save the pictures too"):  # the files are wanted
        out = _generate(_deck_runner(tmp_path, said))
        assert out["status"] == "asking" and out["data"]["needs_place"] and not fake.bodies, said
    # A place said for the pictures is where they go.
    out = _generate(_deck_runner(tmp_path, "Make a tea presentation with pictures and save the pictures on my desktop"))
    assert out["ok"] and [Path(p).parent for p in out["data"]["paths"]] == [tmp_path / "Desktop"] * 3
    # A plain picture keeps its own shape and its description as it was given.
    fake.bodies.clear()
    r = _deck_runner(tmp_path, "Make me three pictures of tea and save them on my desktop")
    out = _generate(r)
    assert out["ok"] and "for_deck" not in out["data"] and sorted(b["input"] for b in fake.bodies) == sorted(SCENES)
    assert not any("16:9" in json.dumps(b) for b in fake.bodies)


def test_in_a_private_conversation_the_deck_pictures_are_still_asked_about(tmp_path, service, monkeypatch):
    from voxling.core import private

    monkeypatch.setattr(private, "active", lambda: True)
    fake = service(ImageService())
    out = _generate(_deck_runner(tmp_path, POSTER_WORDS[0]))
    assert out["status"] == "asking" and not fake.bodies and not (tmp_path / "Documents" / "Voxling").exists()


def test_asking_for_the_picture_files_is_told_from_saving_the_deck():
    for said in ("save the pictures on my desktop", "keep the images", "give me the image files too",
                 "احفظ الصور في مجلد الصور", "guarda las imágenes en el escritorio",
                 "enregistre les images sur le bureau", "bewaar de afbeeldingen op het bureaublad"):
        assert save_place.asks_for_pictures(said), said
    for said in ("make a presentation with pictures and save it on my desktop", "save the presentation with pictures on the desktop",
                 "احفظ العرض مع الصور على سطح المكتب", "make a deck. Save it. Pictures on every slide",
                 "guarda la presentación con imágenes en el escritorio", "a deck with a picture on each slide"):
        assert not save_place.asks_for_pictures(said), said


@pytest.mark.parametrize("key", ["mock-gemini-api-key", VOXLING_KEY], ids=["own key", "voxling key"])
def test_five_pictures_are_made_at_the_same_time(tmp_path, service, key):
    """30 Dec 2026: five took 42 s, two at a time. Five that each take 0.3 s are done in well under 0.9 s."""
    fake = service(ImageService(delay=0.3, key=key))
    r = _deck_runner(tmp_path, OPEN_WORDS[0])
    r.secrets["gemini"] = key
    started = time.perf_counter()
    out = asyncio.run(r.call("images.generate", {"prompts": [f"tea scene {i}" for i in range(5)]}, mode="background",
                             confirm=approve))
    took = time.perf_counter() - started
    assert out["ok"] and len(out["data"]["paths"]) == 5 and "failed" not in out["data"], out
    assert fake.most == 5 and len(fake.bodies) == 5, "all five were being made together, each asked for once"
    assert 0.3 <= out["data"]["seconds"] < 0.75 and took < 1.4, (out["data"]["seconds"], took)
    assert out["data"]["for_deck"] == "beside"


# =========================================================================== the end-of-job check


def _step(name: str, args: dict, result) -> end_state.Step:
    return end_state.Step(name, args, {"ok": result.ok, "summary": result.summary, "data": result.data,
                                       "verified": result.verified, "seen": result.seen})


def test_the_end_of_job_check_holds_the_deck_to_the_users_words(com, ctx, tmp_path):  # noqa: F811
    names = photos(tmp_path, "a.png", "b.png")
    args = {"slides": with_pictures(TEA[:2], names), "image_layout": "full"}
    made = _step("office.ppt_new", args, run("office.ppt_new", ctx, **args))
    said = POSTER_WORDS[0]

    end = asyncio.run(end_state.look([made], request=said))
    assert not end.complete and end.missing == [
        "the pictures on slides 1, 2 filling the slide with the slide's words inside the picture"]
    assert end.todo == [("office.ppt_update", {"presentation": "Presentation1", "image_layout": "poster"})]

    name, fix = end.todo[0]
    fixed = _step(name, fix, run(name, ctx, **fix))
    end = asyncio.run(end_state.look([made, fixed], request=said))
    assert end.complete and not end.missing and not end.todo, end.text()

    # The same deck, held to other words.
    assert not asyncio.run(end_state.look([made, fixed], request=FULL_WORDS[0])).complete
    assert asyncio.run(end_state.look([made], request=FULL_WORDS[0])).complete
    assert asyncio.run(end_state.look([made], request=OPEN_WORDS[0])).complete
    beside = asyncio.run(end_state.look([made], request=BESIDE_WORDS[0]))
    assert beside.missing == ["the pictures on slides 1, 2 beside the text"]


def test_a_slide_that_could_not_be_made_a_poster_is_reported_and_not_tried_again(com, ctx, tmp_path):  # noqa: F811
    assert run("office.ppt_new", ctx, slides=TEA[:1]).ok
    deck = deck_of(com)
    own = FakePptPicture(800, 450)
    own.Name = office._PP_IMAGE_NAME  # a picture placed before Voxling kept keys: no file of it is known
    own.Delete = lambda: deck.slides[0].Shapes.items.remove(own)
    deck.slides[0].Shapes.items.append(own)
    r = run("office.ppt_update", ctx, image_layout="poster")
    assert not r.ok and "Slide 1 is NOT a poster" in r.summary and "give its picture file as image" in r.summary
    assert all(box.Visible == office._MSO_TRUE for box in text_boxes(deck.slides[0])) and own in deck.slides[0].Shapes.items
    end = asyncio.run(end_state.look([_step("office.ppt_update", {"image_layout": "poster"}, r)], request=POSTER_WORDS[1]))
    assert not end.complete and not end.todo
    assert end.missing == ["the picture on slide 1 filling the slide with the slide's words inside the picture"]


def test_the_real_app_check_does_nothing_unless_told_and_says_it_spends_credit(monkeypatch, capsys):
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "poster_deck.py"
    spec = importlib.util.spec_from_file_location("poster_deck_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "SPENDS IMAGE CREDIT" in module.__doc__ and "WITHOUT saving" in module.__doc__
    monkeypatch.setattr("sys.argv", ["poster_deck.py"])
    monkeypatch.setattr(module.tempfile, "mkdtemp", lambda **_kw: pytest.fail("a folder was made"))
    assert module.main() == 0
    assert "Nothing was done." in capsys.readouterr().out
    assert [len(said["slides"]) for said in (module.ENGLISH, module.ARABIC)] == [3, 3] and len(module.SCENES) == 3
    assert deck_wishes.layout(module.ENGLISH["request"]) == deck_wishes.layout(module.ARABIC["request"]) == "poster"


def test_the_skill_list_grew_by_the_new_option_only():
    """The list of skills in a prompt has a size limit; every other line of it is as it was."""
    from voxling.skills.base import load_all
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue

    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) <= CATALOGUE_BUDGET
    line, = [l for l in text.splitlines() if l.startswith("images.generate(")]
    assert ", for_deck?" in line
    for name in ("office.ppt_new(", "office.ppt_update("):
        assert "image_layout?" in next(l for l in text.splitlines() if l.startswith(name))
    import copy

    old = dict(registry)
    old["images.generate"] = copy.copy(registry["images.generate"])
    plain = dict(registry["images.generate"].params)
    plain["properties"] = {k: v for k, v in plain["properties"].items() if k != "for_deck"}
    old["images.generate"].params = plain
    before = catalogue(old, budget=CATALOGUE_BUDGET - len(", for_deck?"))
    assert before.splitlines() == [l.replace(", for_deck?", "") for l in text.splitlines()]


@pytest.mark.parametrize("line", [
    "The information should be inside the pictures themselves", "I want the info to be in the pictures", "Put the details in each picture",
    "the information must be part of the image", "la información debe ir dentro de las imágenes", "les informations doivent être dans les images",
    "de informatie moet in de afbeeldingen staan", "بدي المعلومات تكون داخل الصور نفسها"])
def test_the_information_inside_the_pictures_is_the_text_inside_them(line):
    """31 Dec 2026: said so, it was understood as no layout at all."""
    assert deck_wishes.layout(line) == "poster"


@pytest.mark.parametrize("line", [
    "Make a deck from the information in this picture", "Use the information inside the picture to make a presentation",
    "summarize the details inside the image", "not the information inside the pictures", "find more information about the picture",
    "add information and pictures to the slides"])
def test_what_a_picture_shows_is_no_layout(line):
    assert deck_wishes.layout(line) == ""


@pytest.mark.parametrize("lines, want", [
    (["the text should be inside the pictures", "and each picture should fill its slide"], "poster"),
    (["each picture should fill its slide", "the text should be inside the pictures"], "poster"),
    (["the text should be inside the pictures", "make it blue", "I want the pictures to fill the slides"], "poster"),
    (["the text should be inside the pictures", "no, the pictures as the background with the text on top"], "full"),
    (["the pictures beside the text", "each picture should fill its slide"], "full"),
    (["the text should be inside the pictures", "just make sure each picture fills the slide"], "poster"),
    (["the text should be inside the pictures", "put the pictures beside the text"], "beside")])
def test_pictures_that_fill_their_slides_take_no_text_out_of_them(lines, want):
    assert deck_wishes.layout(lines) == want


INSIDE_THEM = "the text should be inside the pictures"


@pytest.mark.parametrize("line", [
    "The information should not be inside the pictures", "La información no debe ir dentro de las imágenes",
    "les informations ne doivent pas être dans les images", "de informatie mag niet binnen de afbeeldingen staan", "المعلومات لا تكون داخل الصور",
    "The text should not be in the pictures", "the text shouldn't be inside the pictures", "el texto no debe estar en las imágenes",
    "le texte ne doit pas être dans les images", "De tekst mag niet in de afbeeldingen staan", "النص ما يكون داخل الصور",
    "the pictures should not fill the whole slide"])
def test_a_not_in_the_middle_of_the_words_rules_the_layout_out(line):
    assert deck_wishes.layout(line) == ""
    assert deck_wishes.layout([INSIDE_THEM, line]) == ""


@pytest.mark.parametrize("line", [
    "take the text out of the pictures", "remove the text from the pictures", "no, without text on the pictures", "I don't want the text inside the pictures",
    "quita el texto de las imágenes", "enlève le texte des images", "haal de tekst uit de afbeeldingen", "ما بدي النص داخل الصور", "شيل النص من الصور"])
def test_what_is_taken_back_is_not_forced_on_the_model(line):
    assert deck_wishes.layout(line) == "" == deck_wishes.layout([INSIDE_THEM, line])
    deck = {"slides": [{"title": "Tea", "image": "a.png"}], "image_layout": "beside"}
    assert deck_wishes.settle("office.ppt_new", deck, [INSIDE_THEM, line]) == (deck, "")
    assert deck_wishes.layout([INSIDE_THEM, line, "put the text back inside the pictures"]) == "poster"
    assert deck_wishes.layout([INSIDE_THEM, "don't send it"]) == "poster"


@pytest.mark.parametrize("line", [
    "use the text in this photo", "make a presentation with the information inside the picture on my desktop", "I want a deck with the details inside the pictures I sent you",
    "اعمل عرض عن المعلومات داخل الصورة", "a slide with details of the part of the picture that is damaged",
    "Add bullet points about what is inside the images", "The facts should be in pictures and charts",
    "make a deck with the text in the picture on my desktop", "haz una presentación con la información dentro de la imagen de mi escritorio",
    "fais une présentation sur les informations à l'intérieur de l'image"])
def test_a_picture_that_is_to_be_read_is_no_layout(line):
    assert deck_wishes.layout(line) == ""


@pytest.mark.parametrize("line", ["no, just make the pictures full screen", "actually make the pictures full screen", "no, mejor las imágenes a pantalla completa",
                                  "non, plutôt des images en plein écran", "nee, liever schermvullende afbeeldingen", "لا، خلي الصور ملء الشاشة"])
def test_a_change_of_mind_wins_over_what_was_said_before(line):
    assert deck_wishes.layout([INSIDE_THEM, line]) == "full"


def test_words_that_are_not_clear_leave_the_models_own_choice():
    unclear, clear = "a deck about tea with the details inside each picture", "the details should be inside the pictures"
    deck = {"slides": [{"title": "Tea", "image": "a.png"}]}
    assert deck_wishes.settle("office.ppt_new", {**deck, "image_layout": "beside"}, [unclear])[0]["image_layout"] == "beside"
    assert deck_wishes.settle("office.ppt_new", {**deck, "image_layout": "beside"}, [clear])[0]["image_layout"] == "poster"
    assert deck_wishes.settle("images.generate", {"prompt": "tea", "for_deck": "full"}, [unclear])[0]["for_deck"] == "full"
    for said, missing in ((unclear, []), (clear, [1])):  # and the look at the end asks for no other one
        end = end_state.EndState()
        step = end_state.Step("office.ppt_new", {}, {"ok": True, "data": {"presentation": "Tea.pptx", "layouts": {"1": "beside"}}}, "")
        end_state._deck_pictures(end, [step], said, "")
        assert len(end.missing) == len(missing)


INFO_INSIDE = "The information should be inside the pictures"


@pytest.mark.parametrize("line, known", [
    ("No, the information should be beside the pictures", True), ("Actually put the information next to the pictures", True),
    ("put the details beside the images instead", True), ("la información debe ir al lado de las imágenes", True),
    ("لا، المعلومات تكون بجانب الصور", True), ("non, les informations à côté des images", True),
    ("de informatie moet naast de afbeeldingen staan", True),
    ("the information should be under the pictures", False), ("No, next to the pictures", False), ("take it out of the pictures", False),
    ("put the text above", False), ("just make normal slides", False), ("no, la información debajo de las imágenes", False),
    ("حط المعلومات تحت الصور", False), ("les informations doivent être sous les images", False), ("nee, de informatie onder de afbeeldingen", False)])
def test_the_last_line_about_where_the_text_goes_ends_an_earlier_wish(line, known):
    """31 Dec 2026: "beside the pictures" was said last, the worker asked for that, and the deck was forced to be a poster."""
    assert deck_wishes.layout([INFO_INSIDE, line]) == ("beside" if known else "")
    deck = {"slides": [{"title": "Tea", "image": "a.png"}], "image_layout": "beside"}
    assert deck_wishes.settle("office.ppt_new", deck, [INFO_INSIDE, line]) == (deck, "")
    assert deck_wishes.settle("office.ppt_new", deck, [INFO_INSIDE], said=[INFO_INSIDE, line]) == (deck, ""), "said while the job ran"


@pytest.mark.parametrize("line, want", [
    ("Make a deck with the text inside the pictures, not beside them", "poster"), ("a deck without bullet points, with the text inside the pictures", "poster"),
    ("no animations, and the picture should fill the whole slide", "full"), ("sin animaciones y con el texto dentro de las imágenes", "poster"),
    ("sans animations et le texte dans les images", "poster"), ("geen animaties en de tekst in de afbeeldingen", "poster"),
    ("بدون حركات والنص داخل الصور", "poster"), ("don't put the text inside the pictures", ""), ("no animations and no text inside the pictures", "")])
def test_a_not_about_something_else_rules_no_layout_out(line, want):
    assert deck_wishes.layout(line) == want


@pytest.mark.parametrize("line", ["the pictures should have no people in them", "no emojis please", "save it under my documents",
                                  "use a yellow background", "change the title of slide 2 and use a better picture of tea"])
def test_a_later_line_about_something_else_ends_no_wish(line):
    assert deck_wishes.layout([INFO_INSIDE, line]) == "poster"
