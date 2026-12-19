"""Windows OCR (voxling.win.ocr): matching, box mapping and language choice against a fake WinRT layer,
plus one real recognition of a synthetic picture when Windows has OCR installed."""
from __future__ import annotations

import io
import os
import sys
import types
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from voxling.win import ocr
from voxling.win.ocr import OcrLine, OcrResult, OcrWord, norm, similar


# --------------------------------------------------------------------------- matching (pure)


def line(*words, y=10, h=16, x=10, gap=8, width=None):
    out, cx = [], x
    for w in words:
        ww = width or 9 * len(w)
        out.append(OcrWord(w, (cx, y, cx + ww, y + h)))
        cx += ww + gap
    return OcrLine(" ".join(words), (out[0].box[0], y, out[-1].box[2], y + h), out)


def test_norm_folds_case_punctuation_accents_and_arabic_variants():
    assert norm("Sign-In!") == "signin"
    assert norm("Café") == "cafe"
    assert norm("ＡＢＣ") == "abc"
    assert norm("إلغاء") == norm("الغاء")
    assert norm("مُحَمَّد") == norm("محمد")


def test_similar_forgives_small_ocr_slips_but_not_other_numbers():
    assert similar("submit", "submit") == 1.0
    assert similar("he1lo", "hello") > 0.9  # a digit read for a letter
    assert similar("settings", "setings") >= 0.85
    assert similar("ok", "on") == 0.0  # short words must be exact
    assert similar("budget2026", "budget2025") == 0.0
    assert similar(norm("تسجيل"), norm("تسحل")) >= 0.85  # Arabic dots lost by OCR
    assert similar(norm("الدخول"), norm("الدحول")) >= 0.9
    assert similar("cancel", "delete") == 0.0


def test_find_matches_words_and_phrases_best_first():
    r = OcrResult([line("Click", "Submit", "to", "send", y=10), line("Submit", y=60), line("Sign", "in", y=100),
                   line("Signin", y=140)], 800, 600, "en-US")
    boxes = r.find("submit")
    assert len(boxes) == 2
    assert boxes[0][1] == 60, "the line that reads exactly the phrase comes first"
    signs = r.matches("Sign in")
    assert [m.line for m in signs] == [2, 3], "two words, and the same words run together"
    assert signs[0].whole_line and signs[0].box == (10, 100, 10 + 36 + 8 + 18, 116)
    assert r.find("Sign up") == [] and r.find("") == []
    assert r.text.splitlines()[0] == "Click Submit to send"


def test_find_reads_right_to_left_lines_in_reading_order():
    # Windows lists an Arabic line's words left to right on the screen: the last word read comes first.
    words = [OcrWord("الدحول", (100, 10, 160, 30)), OcrWord("تسحل", (170, 10, 220, 30))]
    r = OcrResult([OcrLine("الدحول تسحل", (100, 10, 220, 30), words)], 400, 100, "ar-SA")
    assert r.find("تسجيل الدخول") == [(100, 10, 220, 30)]
    assert r.find("الدخول تسجيل") == []


# --------------------------------------------------------------------------- a fake WinRT layer


class _Lang:
    def __init__(self, tag):
        self.language_tag = tag


class _Rect:
    def __init__(self, x, y, w, h):
        self.x, self.y, self.width, self.height = x, y, w, h


class _Op:
    def __init__(self, result):
        self._result = result

    def get(self):
        return self._result


class _Bitmap:
    made: list = []

    def __init__(self, buf, fmt, w, h):
        self.w, self.h, self.fmt, self.size = w, h, fmt, len(buf)
        _Bitmap.made.append(self)

    @classmethod
    def create_copy_from_buffer(cls, buf, fmt, w, h):
        return cls(buf, fmt, w, h)

    def close(self):
        pass


class _Engine:
    created: list = []

    def __init__(self, tag):
        self.recognizer_language = _Lang(tag)
        _Engine.created.append(tag)

    def recognize_async(self, bitmap):
        # One word "Submit" at (40, 20)-(100, 36) of the *source* picture, scaled like the bitmap.
        k = bitmap.w / 200
        word = types.SimpleNamespace(text="Submit", bounding_rect=_Rect(40 * k, 20 * k, 60 * k, 16 * k))
        ln = types.SimpleNamespace(text="Submit", words=[word])
        return _Op(types.SimpleNamespace(lines=[ln], text="Submit"))


class _OcrEngine:
    available_recognizer_languages = [_Lang("en-US"), _Lang("ar-SA")]
    max_image_dimension = 10000

    @staticmethod
    def try_create_from_language(lang):
        return _Engine(lang.tag)


@pytest.fixture
def fake_winrt(monkeypatch):
    _Bitmap.made, _Engine.created = [], []
    mods = {
        "winrt.windows.media.ocr": types.SimpleNamespace(OcrEngine=_OcrEngine),
        "winrt.windows.graphics.imaging": types.SimpleNamespace(
            SoftwareBitmap=_Bitmap, BitmapPixelFormat=types.SimpleNamespace(GRAY8="gray8")),
        "winrt.windows.globalization": types.SimpleNamespace(
            Language=lambda tag: types.SimpleNamespace(tag=tag),
            ApplicationLanguages=types.SimpleNamespace(languages=["nl-NL", "ar-JO", "en-US"])),
    }
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(sys, "platform", "win32")
    for attr, value in (("_engines", {}), ("_profile", None), ("_available", None), ("_limit", None)):
        monkeypatch.setattr(ocr, attr, value)
    yield
    # the next test (or the real one) must look again
    ocr._available = None


def test_recognize_enlarges_a_small_picture_and_maps_boxes_back(fake_winrt):
    img = Image.new("RGB", (200, 100), "white")
    r = ocr.recognize(img)
    assert ocr.available()
    assert (_Bitmap.made[-1].w, _Bitmap.made[-1].h) == (400, 200), "2x for a small source"
    assert _Bitmap.made[-1].fmt == "gray8" and _Bitmap.made[-1].size == 400 * 200
    assert (r.width, r.height) == (200, 100)
    assert r.lines[0].words[0].box == (40, 20, 100, 36), "boxes are in the caller's pixels"
    assert r.find("submit") == [(40, 20, 100, 36)]
    r = ocr.recognize(img, scale=1.0)
    assert (_Bitmap.made[-1].w, _Bitmap.made[-1].h) == (200, 100)
    assert r.lines[0].box == (40, 20, 100, 36)


def test_recognize_takes_png_and_jpeg_bytes(fake_winrt):
    for fmt in ("PNG", "JPEG"):
        buf = io.BytesIO()
        Image.new("RGB", (200, 50), "white").save(buf, fmt)
        assert ocr.recognize(buf.getvalue()).find("Submit")
    with pytest.raises(TypeError):
        ocr.recognize("not a picture")


def test_a_big_picture_is_capped_at_what_windows_accepts(fake_winrt, monkeypatch):
    monkeypatch.setattr(_OcrEngine, "max_image_dimension", 1000)
    ocr.recognize(Image.new("L", (4000, 500), 255))
    assert max(_Bitmap.made[-1].w, _Bitmap.made[-1].h) <= 1000


def test_languages_are_tried_in_order_and_matched_by_language(fake_winrt):
    img = Image.new("RGB", (200, 100), "white")
    assert ocr.recognize(img, ["fr-FR", "ar-EG"]).language == "ar-SA", "fr is not installed; ar-EG reads as ar-SA"
    assert ocr.recognize(img, ["en"]).language == "en-US"
    # Default: the Windows profile languages (nl has no OCR, ar-JO comes next).
    assert ocr.recognize(img).language == "ar-SA"
    assert _Engine.created == ["ar-SA", "en-US"], "one engine per language, kept"
    assert ocr.installed_languages() == ["en-US", "ar-SA"]


def test_available_is_false_and_quiet_without_ocr(monkeypatch):
    monkeypatch.setattr(ocr, "_available", None)
    monkeypatch.setattr(sys, "platform", "linux")
    assert ocr.available() is False
    monkeypatch.setattr(ocr, "_available", None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winrt.windows.media.ocr", None)  # "not installed"
    assert ocr.available() is False
    with pytest.raises(RuntimeError):
        ocr.recognize(Image.new("RGB", (10, 10)))
    monkeypatch.setattr(ocr, "_available", None)


# --------------------------------------------------------------------------- the real engine


def _real_available() -> bool:
    ocr._available = None
    return ocr.available()


def _arabic_patch(text: str, size: int) -> Image.Image | None:
    """Arabic needs shaping, which Pillow without libraqm lacks: draw it with Qt, offscreen."""
    font_file = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "tahoma.ttf"
    if not font_file.exists():
        return None
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QImage, QPainter

    _app = QGuiApplication.instance() or QGuiApplication([])
    fid = QFontDatabase.addApplicationFont(str(font_file))
    families = QFontDatabase.applicationFontFamilies(fid)
    if not families:
        return None
    qi = QImage(520, 80, QImage.Format_RGB32)
    qi.fill(QColor("white"))
    p = QPainter(qi)
    f = QFont(families[0])
    f.setPixelSize(size)
    p.setFont(f)
    p.setPen(QColor("black"))
    p.drawText(QRect(10, 0, 500, 80), Qt.AlignLeft | Qt.AlignVCenter, text)
    p.end()
    return Image.frombuffer("RGBA", (520, 80), bytes(qi.constBits()), "raw", "BGRA", qi.bytesPerLine(), 1).convert("RGB")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows OCR")
def test_real_ocr_reads_a_synthetic_window():
    if not _real_available():
        pytest.skip("no OCR language is installed in Windows")
    img = Image.new("RGB", (900, 260), (250, 250, 250))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("segoeui.ttf", 18)
    except OSError:
        font = ImageFont.truetype("arial.ttf", 18)
    d.text((20, 20), "File   Edit   View   Help", fill=(20, 20, 20), font=font)
    d.text((20, 70), "Already have an account? Sign in", fill=(20, 20, 20), font=font)
    d.rounded_rectangle((20, 120, 160, 160), 6, fill=(0, 103, 192))
    d.text((52, 128), "Submit", fill=(255, 255, 255), font=font)
    r = ocr.recognize(img, ["en-US"])
    assert r.language.startswith("en"), "English OCR is installed with every English Windows"
    sign = d.textbbox((20, 70), "Already have an account? Sign in", font=font)
    boxes = r.find("Sign in")
    assert len(boxes) == 1
    x1, y1, x2, y2 = boxes[0]
    assert sign[1] - 6 <= y1 and y2 <= sign[3] + 6 and x2 >= sign[2] - 10 and x1 > sign[0] + 150
    sub = r.find("submit")
    assert len(sub) == 1 and 20 <= sub[0][0] and sub[0][2] <= 160 and 120 <= sub[0][1] and sub[0][3] <= 160
    assert len(r.find("View")) == 1

    langs = ocr.installed_languages()
    if any(t.lower().startswith("ar") for t in langs):
        patch = _arabic_patch("تسجيل الدخول إلى الحساب", 28)
        if patch is not None:
            ar = ocr.recognize(patch, ["ar"])
            assert ar.language.lower().startswith("ar")
            assert ar.find("الدخول"), "an Arabic word is found"
            assert ar.find("تسجيل الدخول"), "and an Arabic phrase, in reading order"
