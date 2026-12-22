"""0.5.2: Arabic is written in Tajawal, and no blue is left in the orb.

The user asked for Tajawal (SIL Open Font License, bundled in ui/assets/fonts) for the Arabic
interface and for Arabic words anywhere: captions, the orb's bubbles, the panel, Settings, setup,
history and the tray menu. Latin words keep the Latin UI font, and without the bundled files (a
broken install) Arabic falls back to Segoe UI or Tahoma as before.

The orb became orange liquid glass in 0.5.1; the user's screenshot of a blue orb was 0.5.0. These
tests paint every orb state in every place it is drawn (the overlay's stills at small sizes, the
tray icon, the orb glass panes draw, setup's scene) and count blue pixels.

Offscreen only: no window reaches the user's screen.
"""
from __future__ import annotations

import colorsys
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFontDatabase, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget

from voxling.ui import i18n, theme

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "src" / "voxling" / "ui" / "assets" / "fonts"
ARABIC = "افتح بريدي واكتب إلى سارة"


@pytest.fixture
def app():
    qapp = QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests paint widgets; they only run on Qt's offscreen platform")
    assert theme.load_fonts(), "the bundled Tajawal files load"
    yield qapp
    i18n.set_language("en")


# --------------------------------------------------------------------------- Tajawal


def test_the_arabic_interface_leads_with_tajawal(app):
    from voxling.ui import shell_glass as SG

    i18n.set_language("ar")
    assert theme.ui_families()[0] == theme.TAJAWAL
    assert theme.font(10).families()[0] == theme.TAJAWAL
    assert theme.font(10, 600).family() in theme.ARABIC_FAMILIES
    # The style sheets every window and menu take their type from.
    assert re.search(r'font-family: "Tajawal"', SG.shell_stylesheet(theme.LIGHT))
    assert re.search(r'font-family: "Tajawal"', theme.stylesheet(theme.DARK))
    # Every weight the UI asks for has a face: Regular, Medium, Bold (600 takes Bold).
    assert set(QFontDatabase.styles(theme.TAJAWAL)) >= {"Regular", "Medium", "Bold"}


def test_other_languages_keep_their_font_and_arabic_words_take_tajawal(app):
    i18n.set_language("en")
    fams = theme.ui_families()
    assert fams[0] != theme.TAJAWAL and fams[1] == theme.TAJAWAL, "Tajawal right after the UI font"
    base = theme.font(11, 500)
    assert base.families()[0] != theme.TAJAWAL
    ar = theme.for_text(base, "Sure, " + ARABIC)
    assert ar.families()[0] == theme.TAJAWAL
    assert (ar.pointSizeF(), ar.weight()) == (base.pointSizeF(), base.weight())
    assert theme.font(9.5, text=ARABIC).families()[0] == theme.TAJAWAL
    assert theme.for_text(base, "open my mail") is base
    assert theme.for_text(base, "0:47") is base
    # Persian and Urdu letters are Arabic script too; Hebrew is not.
    assert theme.has_arabic("سلام، چطوری؟") and theme.has_arabic("\ufefb")
    assert not theme.has_arabic("שלום") and not theme.has_arabic("")


def test_latin_words_in_the_arabic_interface_keep_the_latin_font(app):
    i18n.set_language("ar")
    f = theme.font(11)
    assert f.families()[0] == theme.TAJAWAL
    latin = theme.for_text(f, "open my mail")
    assert latin.families()[0] != theme.TAJAWAL and theme.TAJAWAL in latin.families()
    assert theme.for_text(f, "حسب Windows").families()[0] == theme.TAJAWAL, "mixed words: Tajawal"


def test_captions_and_bubbles_on_the_orb_are_laid_out_in_tajawal(app):
    from voxling.ui.overlay_paint import caption_font, label_font, layout_tail, layout_text, say_font

    i18n.set_language("en")
    block = layout_tail(ARABIC, caption_font(), 300, 2)
    assert block.layout.font().families()[0] == theme.TAJAWAL
    assert layout_text(ARABIC, say_font(), 300, 4).layout.font().families()[0] == theme.TAJAWAL
    assert layout_text("Click 'New message'", label_font(), 300, 2).layout.font().families()[0] != theme.TAJAWAL
    # Nothing is cut: two Arabic lines are as tall as their line spacing says.
    two = layout_text(ARABIC + " " + ARABIC + " " + ARABIC, caption_font(), 160, 2)
    assert two.layout.lineCount() == 2
    assert two.height >= 2 * two.layout.lineAt(0).height() - 0.5


def test_arabic_typed_in_an_english_window_switches_to_tajawal(app):
    from voxling.ui import shell_glass as SG

    i18n.set_language("en")
    host = QWidget()
    host.setStyleSheet(SG.shell_stylesheet(theme.LIGHT))
    field = QLineEdit(host)
    field.ensurePolished()
    assert field.font().families()[0] != theme.TAJAWAL
    theme.mark_script(field, ARABIC)
    assert field.property("script") == "arabic"
    assert field.font().families()[0] == theme.TAJAWAL
    theme.mark_script(field, "hello")
    assert field.property("script") == ""
    assert field.font().families()[0] != theme.TAJAWAL
    host.deleteLater()


def test_painted_text_widgets_pick_tajawal_for_arabic(app):
    from voxling.ui import widgets as W

    i18n.set_language("en")
    seg = W.Segmented([("en", "English"), ("ar", "العربية")], "en")
    assert theme.for_text(seg._font(True), "العربية").families()[0] == theme.TAJAWAL
    button = W.GlassButton("العربية")
    assert button._font().families()[0] == theme.TAJAWAL
    assert W.GlassButton("Next")._font().families()[0] != theme.TAJAWAL
    seg.deleteLater()
    button.deleteLater()


NO_FONTS = """
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from voxling.ui import i18n, shell_glass as SG, theme

app = QApplication(["voxling-tests", "-platform", "offscreen"])
assert theme.load_fonts(Path(sys.argv[1])) is False, "an empty folder loads nothing"
assert not theme.tajawal_ready()
i18n.set_language("ar")
assert theme.TAJAWAL not in theme.ui_families()
assert theme.ui_families()[0] in ("Segoe UI", "Tahoma", "Arial")
f = theme.font(10)
assert theme.for_text(f, sys.argv[2]) is f
assert theme.arabic_rule() == ""
assert "Tajawal" not in SG.shell_stylesheet(theme.LIGHT)
assert theme.load_fonts(theme.FONT_DIR), "the bundled files load once they are there"
print("fell back cleanly")
"""


def test_without_the_font_files_arabic_falls_back_cleanly(tmp_path):
    """In a process of its own, where the fonts were never loaded. Removing them from this one, with widgets of earlier
    tests still around, corrupted Qt's memory now and then and ended the whole run. The app never removes its fonts."""
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8", QT_QPA_PLATFORM="offscreen")
    run = subprocess.run([sys.executable, "-c", NO_FONTS, str(tmp_path), ARABIC], env=env, capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=120, stdin=subprocess.DEVNULL)
    assert run.returncode == 0 and "fell back cleanly" in run.stdout, run.stderr


def test_the_app_loads_the_fonts_before_any_window():
    src = (ROOT / "src" / "voxling" / "app.py").read_text(encoding="utf-8")
    start = src.index("app = QApplication(")
    assert start < src.index("theme.load_fonts()") < src.index("settings = load_settings()")


# --------------------------------------------------------------------------- packaging


def test_the_tajawal_files_and_licence_are_bundled():
    for name in theme.FONT_FILES:
        data = (FONTS / name).read_bytes()
        assert data[:4] == b"\x00\x01\x00\x00", f"{name} is a TrueType font"
        assert len(data) > 40_000
    licence = (FONTS / "OFL.txt").read_text(encoding="utf-8")
    assert "SIL Open Font License" in licence and "Boutros" in licence
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "Tajawal" in notice and "SIL Open Font License" in notice and "OFL.txt" in notice
    spec = (ROOT / "packaging" / "voxling.spec").read_text(encoding="utf-8")
    assert '"ui/assets/fonts/*"' in spec
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"ui/assets/fonts/*"' in project
    smoke = (ROOT / "packaging" / "smoke_test.ps1").read_text(encoding="utf-8")
    for name in (*theme.FONT_FILES, "OFL.txt"):
        assert f"_internal\\voxling\\ui\\assets\\fonts\\{name}" in smoke, f"the smoke test checks {name} is installed"


# --------------------------------------------------------------------------- the orb is orange


def _hue(hex_color: str) -> float:
    c = QColor(hex_color)
    return colorsys.rgb_to_hls(c.redF(), c.greenF(), c.blueF())[0] * 360.0


def _blue_pixels(img: QImage) -> int:
    n = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.alpha() < 60:
                continue
            h, light, s = colorsys.rgb_to_hls(c.redF(), c.greenF(), c.blueF())
            if s > 0.35 and 0.15 < light < 0.9 and 190.0 <= h * 360.0 <= 270.0:
                n += 1
    return n


def test_no_blue_or_aurora_colour_is_left_in_the_orb_colours():
    source = (ROOT / "src" / "voxling" / "ui" / "theme.py").read_text(encoding="utf-8")
    assert "AURORA" not in source
    for path in (ROOT / "src" / "voxling" / "ui").glob("*.py"):
        assert "aurora" not in path.read_text(encoding="utf-8").lower(), path.name
    colours = [c for look in theme.ORB_COLORS.values() for c in look] + list(theme.LIQUID)
    colours += list(theme.STATE_COLORS.values()) + [theme.INK_STROKE, theme.INK_CORE]
    for c in colours:
        assert not 190.0 <= _hue(c) <= 270.0, f"{c} is blue"


def test_every_orb_state_paints_orange_at_every_size(app):
    from voxling.ui.overlay_model import VISUAL_STATES
    from voxling.ui.overlay_paint import paint_orb_still

    for dark in (False, True):
        for state in VISUAL_STATES:
            for d in (12, 20, 40):
                img = QImage(int(d * 2.2) + 12, int(d * 2.2) + 12, QImage.Format.Format_ARGB32_Premultiplied)
                img.fill(Qt.GlobalColor.transparent)
                p = QPainter(img)
                paint_orb_still(p, QPointF(img.width() / 2, img.height() / 2), d / 2.0, state, dark=dark)
                p.end()
                assert _blue_pixels(img) == 0, f"the {state} orb at {d} px ({'dark' if dark else 'light'})"


def test_the_tray_icon_and_glass_pane_orbs_are_orange(app):
    from voxling.ui import onboarding
    from voxling.ui import shell_glass as SG
    from voxling.ui import widgets as W
    from voxling.ui.overlay_model import VISUAL_STATES

    for state in (*W.TRAY_STATES, "brand"):
        for frame in range(8 if state == "busy" else 1):
            for size in (16, 24, 32):
                pm = QPixmap(size, size)
                pm.fill(Qt.GlobalColor.transparent)
                p = QPainter(pm)
                W._paint_tile(p, float(size), state, frame)
                p.end()
                assert _blue_pixels(pm.toImage()) == 0, f"tray {state} #{frame} at {size}"
    for dark in (False, True):
        for state in VISUAL_STATES:
            for size in (16, 24, 42):
                assert _blue_pixels(SG.orb_pixmap(size, 1.0, dark, state).toImage()) == 0, f"pane orb {state} {size}"
    SG.use_theme("light")
    scene = onboarding.OrbScene()
    assert _blue_pixels(scene.grab().toImage().copy(60, 20, 56, 70)) == 0, "setup's orb above the taskbar"
    scene.deleteLater()
