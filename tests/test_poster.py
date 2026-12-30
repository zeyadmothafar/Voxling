"""Slide words drawn into a picture (``skills.poster``): the saved file itself carries the text.

No model, no network, no Office: made-up pictures in ``tmp_path``, drawn with Qt off screen.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QApplication

from voxling.skills import poster
from voxling.skills.poster import Words

ARABIC = Words.of("رحلة الشاي حول العالم", "", ["يزرع في الجبال العالية", "يقطف باليد في 2026", "يشرب ساخنا أو باردا"])
ENGLISH = Words.of("Tea around the world", "", ["Grown on high slopes", "Picked by hand", "Served hot or iced"])


@pytest.fixture(scope="module", autouse=True)
def qt():
    yield QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])


def picture(path: Path, size=(1600, 900), busy="right") -> Path:
    """A made-up photo: a soft dark gradient, with a bright busy patch on one side."""
    w, h = size
    ramp = np.linspace(40, 110, w, dtype=np.uint8)
    image = Image.fromarray(np.dstack([np.tile(ramp, (h, 1)), np.tile(ramp // 2 + 30, (h, 1)), np.tile(ramp // 3 + 60, (h, 1))]), "RGB")
    draw = ImageDraw.Draw(image)
    x0 = int(w * 0.62) if busy == "right" else int(w * 0.06)
    for i in range(40):  # leaves and cups: sharp edges, where no words should go
        x, y = x0 + (i * 37) % int(w * 0.3), (i * 91) % int(h * 0.8) + int(h * 0.1)
        draw.ellipse((x, y, x + 46, y + 30), fill=(200 + i % 40, 150, 60 + i * 3 % 90))
    image.save(path)
    return path


def white(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("RGB")).min(axis=2) >= 245


# --------------------------------------------------------------------------- the words are in the file


@pytest.mark.parametrize("words, rtl", [(ARABIC, True), (ENGLISH, False)], ids=["arabic", "english"])
def test_the_words_are_drawn_into_the_saved_picture_and_recorded_with_it(tmp_path, words, rtl):
    source = picture(tmp_path / "tea.png", busy="left" if rtl else "right")
    assert not white(Image.open(source)).any(), "the picture itself has no white: every white pixel below is a letter"
    made = poster.compose(source, tmp_path / "out" / "tea poster.png", words)

    assert made.path.is_file() and made.rtl is rtl and made.words == words
    with Image.open(made.path) as image:
        assert image.format == "PNG" and image.size == (1920, 1080) == made.size
        record = json.loads(image.text[poster.RECORD])
        assert image.text["Description"] == words.spoken()  # the words, for anything that reads a picture's description
        letters = white(image)
    # Exactly the text Voxling wrote, recorded with the file.
    assert (record["title"], record["subtitle"], record["bullets"]) == (words.title, "", list(words.bullets))
    assert record["rtl"] is rtl and poster.words_in(made.path) == words and poster.read(source) is None
    # Really drawn: thousands of solid letter pixels, all of them inside the box the record names.
    x, y, w, h = record["box"]
    inside = letters[y:y + h, x:x + w].sum()
    assert inside >= made.ink == record["ink"] and made.ink > 8000
    assert letters.sum() - inside < 40, "no white outside the words' box"
    # ... on the side where reading starts, away from the busy part of the picture.
    assert made.zone == ("right" if rtl else "left")
    columns = np.flatnonzero(letters.any(axis=0))
    assert (columns.min() > 1920 * 0.4) if rtl else (columns.max() < 1920 * 0.6)
    # Lines start at the reading side: flush right for Arabic, flush left for English.
    rows = [np.flatnonzero(row) for row in letters[y:y + h] if row.any()]
    edge = [r.max() for r in rows] if rtl else [r.min() for r in rows]
    assert (max(edge) > x + w - 12) if rtl else (min(edge) < x + 12 + 40)
    # Readable: letters a real size, and white on a band dark enough for them.
    assert made.scale >= poster.MIN_SCALE and made.contrast >= poster.CONTRAST
    assert round(poster._TITLE * 1080 * made.scale) >= 60, "a title at least 60 px tall on a 1080 px slide"
    # And the check Voxling itself runs on the file agrees.
    assert poster.verify(made.path, words)[0] is True


def test_verify_tells_other_words_and_a_picture_without_its_words(tmp_path):
    source = picture(tmp_path / "tea.png")
    made = poster.compose(source, tmp_path / "a.png", ENGLISH)
    other = Words.of("Coffee around the world", "", ENGLISH.bullets)
    assert poster.verify(made.path, other) == (False, '"a.png" was drawn with other words')

    # The same record on a picture that says something else: the letters are not there.
    swapped = poster.compose(source, tmp_path / "b.png", other)
    with Image.open(made.path) as image:
        info = poster.PngInfo()
        info.add_itxt(poster.RECORD, image.text[poster.RECORD])
    Image.open(swapped.path).save(tmp_path / "c.png", pnginfo=info)
    ok, seen = poster.verify(tmp_path / "c.png", ENGLISH)
    assert ok is False and "are not in the picture" in seen and "Tea around the world" in seen

    # The record on the picture with no words at all.
    clean = poster.cover(Image.open(source).convert("RGB"), 16 / 9).resize((1920, 1080))
    clean.save(tmp_path / "d.png", pnginfo=info)
    assert poster.verify(tmp_path / "d.png", ENGLISH)[0] is False

    # White letters on a white picture cannot be read: that is no poster either.
    Image.new("RGB", (1920, 1080), "white").save(tmp_path / "e.png", pnginfo=info)
    ok, seen = poster.verify(tmp_path / "e.png", ENGLISH)
    assert ok is False and "nothing sets the letters" in seen

    assert poster.verify(source)[0] is False and "no words recorded" in poster.verify(source)[1]


def test_arabic_letters_are_joined_and_run_right_to_left(tmp_path):
    """Shaping, not a row of loose letters: the same letter three times is drawn as three different shapes (its
    first, middle and last form), placed from the right."""
    family = poster._family(True)
    assert family == "Tajawal", "the font Voxling ships, which has the Arabic letters"
    layout, _tall = poster._lay("ببب", family, 80, 700, 800, True)
    runs = layout.glyphRuns()
    glyphs = [g for run in runs for g in run.glyphIndexes()]
    assert len(glyphs) == 3 and len(set(glyphs)) == 3 and 0 not in glyphs
    assert all(run.isRightToLeft() for run in runs)
    # Loose letters (a space between them) are three times the same shape.
    loose, _tall = poster._lay("ب ب ب", family, 80, 700, 800, True)
    apart = [g for run in loose.glyphRuns() for g in run.glyphIndexes()]
    assert len(set(apart)) == 2  # the letter alone, and the space
    # Right to left: the first letter said is the one furthest right.
    first, last = layout.lineAt(0).cursorToX(0), layout.lineAt(0).cursorToX(3)
    assert (first[0] if isinstance(first, tuple) else first) > (last[0] if isinstance(last, tuple) else last)
    # A number inside Arabic keeps its own order: 2 is left of 6 in "2026".
    mixed, _tall = poster._lay("عام 2026", family, 80, 700, 800, True)
    line = mixed.lineAt(0)
    at = lambda i: (lambda v: v[0] if isinstance(v, tuple) else v)(line.cursorToX(i))  # noqa: E731
    assert at(5) < at(6) < at(7) < at(1), "the digits run left to right, left of the Arabic word"
    # And the drawn poster differs from one whose letters are in the wrong order.
    right = poster.compose(picture(tmp_path / "p.png"), tmp_path / "right.png", Words.of("سلام عليكم"))
    wrong = poster.compose(tmp_path / "p.png", tmp_path / "wrong.png", Words.of("سلام عليكم"[::-1]))
    assert (white(Image.open(right.path)) != white(Image.open(wrong.path))).sum() > 500
    assert poster.verify(right.path, Words.of("سلام عليكم"))[0] is True


@pytest.mark.parametrize("text", ["Thé glacé à la pêche : déjà prêt", "Té helado: ¿listo? ¡Sí!", "IJsthee met citroen: zó lekker",
                                  "شاي مثلج بالخوخ: جاهز؟ نعم!"], ids=["fr", "es", "nl", "ar"])
def test_every_letter_of_the_five_languages_is_drawn(tmp_path, text):
    made = poster.compose(picture(tmp_path / "p.png"), tmp_path / "out.png", Words.of(text))
    assert poster.verify(made.path, Words.of(text))[0] is True and made.zone in ("bottom", "top")


def test_letters_no_font_has_are_refused_and_never_drawn_as_boxes(tmp_path):
    with pytest.raises(poster.PosterError) as refused:
        poster.compose(picture(tmp_path / "p.png"), tmp_path / "out.png", Words.of("Tea \U00016800\U00016801"))
    assert "no font with these letters" in refused.value.message and not (tmp_path / "out.png").exists()


# --------------------------------------------------------------------------- the picture's shape


@pytest.mark.parametrize("size", [(1024, 1024), (900, 1600), (2400, 800), (1920, 1080)], ids=["square", "tall", "wide", "slide"])
@pytest.mark.parametrize("ratio", [16 / 9, 4 / 3])
def test_any_picture_covers_the_slide_cropped_never_stretched_or_boxed(tmp_path, size, ratio):
    w, h = size
    image = Image.new("RGB", size, (30, 60, 90))
    r = min(w, h) // 4
    ImageDraw.Draw(image).ellipse((w // 2 - r, h // 2 - r, w // 2 + r, h // 2 + r), fill=(230, 120, 20))  # a round sun
    image.save(tmp_path / "sun.png")
    made = poster.compose(tmp_path / "sun.png", tmp_path / "out.png", Words.of("Sun"), ratio=ratio)
    out = np.asarray(Image.open(made.path).convert("RGB")).astype(int)
    assert out.shape[1] / out.shape[0] == pytest.approx(ratio, abs=0.002) and out.shape[0] == 1080
    sun = out[..., 0] > out[..., 2] + 30  # orange, also where the band behind the words darkens it
    ys, xs = np.flatnonzero(sun.any(axis=1)), np.flatnonzero(sun.any(axis=0))
    assert (xs.max() - xs.min()) / (ys.max() - ys.min()) == pytest.approx(1.0, abs=0.03), "still round: not stretched"
    # Covered to every edge: no bars of another colour at the sides, top or bottom.
    for edge in (out[0], out[-1], out[:, 0], out[:, -1]):
        assert (np.abs(edge - np.array([30, 60, 90])).max(axis=1) < 90).mean() > 0.9 or (edge.sum(axis=1) > 0).all()
    assert not ((out[:, :2].sum(axis=(1, 2)) == 0).all() or (out[:2].sum(axis=(0, 2)) == 0).all()), "no black bars"
    crop = poster.cover(image, ratio)
    assert crop.width / crop.height == pytest.approx(ratio, abs=0.01) and (crop.width == w or crop.height == h)


# --------------------------------------------------------------------------- what fits


def test_a_long_title_gets_smaller_letters_then_the_whole_slide_and_too_many_words_are_refused(tmp_path):
    source = picture(tmp_path / "p.png")
    short = poster.compose(source, tmp_path / "a.png", ENGLISH)
    more = Words.of("How tea travelled from the high mountain gardens to every kitchen table in the world", "",
                    ["Grown on high and misty slopes", "Picked by hand, leaf by leaf", "Dried, rolled and sorted",
                     "Shipped across the sea"])
    longer = poster.compose(source, tmp_path / "b.png", more)
    assert longer.scale <= short.scale and longer.scale >= poster.MIN_SCALE and poster.verify(longer.path, more)[0] is True

    essay = Words.of("Tea", "", ["A sentence that goes on and on about tea and its many kinds and makers " * 3] * 9)
    with pytest.raises(poster.PosterError) as refused:
        poster.compose(source, tmp_path / "c.png", essay, number=4)
    assert "Slide 4 has too many words" in refused.value.message and not (tmp_path / "c.png").exists()


def test_bright_pictures_get_a_darker_band_so_the_words_can_be_read(tmp_path):
    Image.new("RGB", (1600, 900), (250, 248, 240)).save(tmp_path / "snow.png")
    made = poster.compose(tmp_path / "snow.png", tmp_path / "out.png", ENGLISH)
    assert made.contrast >= poster.CONTRAST and poster.verify(made.path, ENGLISH)[0] is True
    out = np.asarray(Image.open(made.path).convert("L")).astype(int)
    x, y, w, h = made.record["box"]
    far = out[:, -200:] if made.zone == "left" else out[:, :200]
    assert np.median(out[y:y + h, x:x + w]) < 130 and np.median(far) > 200, "dark only where the words are"


def test_the_picture_file_behind_a_slide_is_found_again_by_a_key_not_a_path(tmp_path):
    source = picture(tmp_path / "p.png")
    made = poster.compose(source, tmp_path / "out.png", ENGLISH)
    key = poster.remember(source, made.path)
    assert key and str(tmp_path) not in key and len(key) == 16
    assert poster.recall(key) == source and poster.recall(key, made=True) == made.path
    assert poster.source_of(made.path) == source and poster.recall("nothing") is None
    source.unlink()
    assert poster.recall(key) is None and poster.source_of(made.path) is None


def test_nothing_is_noted_down_in_a_private_conversation(tmp_path, monkeypatch):
    from voxling.core import private

    monkeypatch.setattr(private, "active", lambda: True)
    assert poster.remember(picture(tmp_path / "p.png")) == "" and not poster._index_path().exists()


def test_the_letters_are_also_found_in_a_slide_as_powerpoint_draws_it(tmp_path):
    """The real-app check exports each slide and looks for the letters there: smaller and a little soft."""
    source = picture(tmp_path / "p.png")
    made = poster.compose(source, tmp_path / "out.png", ARABIC)
    Image.open(made.path).resize((1280, 720), Image.BICUBIC).save(tmp_path / "slide.png")
    assert poster.verify(made.path, ARABIC, shown=tmp_path / "slide.png")[0] is True
    poster.cover(Image.open(source).convert("RGB"), 16 / 9).resize((1280, 720)).save(tmp_path / "bare.png")
    assert poster.verify(made.path, ARABIC, shown=tmp_path / "bare.png")[0] is False  # the picture without its words
    Image.open(made.path).resize((1280, 540)).save(tmp_path / "boxed.png")
    assert poster.verify(made.path, ARABIC, shown=tmp_path / "boxed.png") == (False, '"boxed.png" is not the shape of the picture')
