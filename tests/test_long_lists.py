"""A dropdown or menu longer than its place: one column that scrolls, never rows on top of each other.

Offscreen Qt splits a tall menu into columns as Windows does, so these tests fail on the code before 22 December
2026. The first part drives one list with real mouse, wheel and key events; the second opens lists on made-up
screens (1440, 1080 and 768 px high, 100% to 200%), each scale in a process of its own.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QAccessible, QGuiApplication, QMouseEvent, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from voxling.ui import motion  # noqa: E402
from voxling.ui import shell_glass as SG  # noqa: E402
from voxling.ui import widgets as W  # noqa: E402
from voxling.ui.settings import LIVE_VOICES  # noqa: E402

VOICES = [("", "Default (Google chooses)")] + [(name, f"{name}: {how}") for name, how in LIVE_VOICES]
KEY = Qt.Key


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _still(monkeypatch):
    monkeypatch.setattr(motion, "_preference", "off")


@pytest.fixture
def make(app):
    """A dropdown in a window of its own, near the top of the 800 x 800 offscreen screen."""
    hosts: list[QWidget] = []

    def one(items=VOICES, current: str = "", *, y: int = 60, width: int = 280, editable: bool = False) -> W.Combo:
        host = QWidget()
        hosts.append(host)
        host.setGeometry(200, y, width, 40)
        combo = W.Combo(host, editable=editable)
        combo.setFixedWidth(width)
        combo.set_items(items, current)
        host.show()
        app.processEvents()
        return combo

    yield one
    for h in hosts:
        h.close()
        h.deleteLater()
    app.processEvents()


def opened(combo: W.Combo) -> SG.GlassMenu:
    combo.showPopup()
    QApplication.processEvents()
    return combo.menu


def rects(menu) -> list[QRect]:
    return [menu.actionGeometry(a) for a in menu.actions() if a.isVisible()]


def in_view(menu, action) -> bool:
    r, pane = menu.actionGeometry(action), menu.pane_rect()
    return r.top() >= pane.top() + menu.PAD and r.bottom() + 1 <= pane.bottom() - menu.PAD


def wheel(menu, delta: int, at: QPointF | None = None) -> None:
    at = menu.pane_rect().center() if at is None else at
    QApplication.sendEvent(menu, QWheelEvent(at, QPointF(menu.mapToGlobal(at.toPoint())), QPoint(), QPoint(0, delta),
                                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                             Qt.ScrollPhase.NoScrollPhase, False))


def mouse(menu, kind, at: QPointF, button=Qt.MouseButton.NoButton) -> None:
    QApplication.sendEvent(menu, QMouseEvent(kind, at, QPointF(menu.mapToGlobal(at.toPoint())), button, button,
                                             Qt.KeyboardModifier.NoModifier))


def hover(menu, at: QPointF) -> None:
    for step in range(8, -1, -1):  # Qt waits for the pointer to move a little after a menu opens
        mouse(menu, QEvent.Type.MouseMove, at + QPointF(step, 0))


def click(menu, at: QPointF) -> None:
    hover(menu, at)
    mouse(menu, QEvent.Type.MouseButtonPress, at, Qt.MouseButton.LeftButton)
    mouse(menu, QEvent.Type.MouseButtonRelease, at, Qt.MouseButton.LeftButton)


def lit(menu) -> str | None:
    a = menu.activeAction()
    return a.text() if a is not None else None


# --------------------------------------------------------------------------- the rows


def test_no_two_rows_of_the_voice_list_lie_on_each_other(make):
    menu = opened(make())
    rows = rects(menu)
    assert len(rows) == 31
    assert len({r.left() for r in rows}) == 1, "one column"
    assert all(a.bottom() < b.top() for a, b in zip(rows, rows[1:])), "each row under the one before"
    assert menu.pane_rect().height() < 800 - 2 * menu.M + 1


@pytest.mark.parametrize("i", range(0, 31, 3))
def test_the_list_opens_with_the_current_voice_in_view(make, i):
    menu = opened(make(current=VOICES[i][0]))
    checked = [a for a in menu.actions() if a.isChecked()]
    assert [a.text() for a in checked] == [VOICES[i][1]]
    assert in_view(menu, checked[0])
    top = menu.pane_rect().top() + menu.PAD
    assert any(r.top() == top for r in rects(menu)), "the first row in view is whole"


def test_every_voice_can_be_picked_with_the_mouse(make):
    combo = make()
    for value, words in VOICES:
        menu = opened(combo)
        action = next(a for a in menu.actions() if a.text() == words)
        for _ in range(40):
            if in_view(menu, action):
                break
            wheel(menu, -120 if menu.actionGeometry(action).top() > menu.height() / 2 else 120)
        at = QPointF(menu.actionGeometry(action).center())
        hover(menu, at)
        assert lit(menu) == words, "the row under the pointer lights up"
        click(menu, at)
        QApplication.processEvents()
        assert (combo.data(), combo.currentText()) == (value, words)
        assert combo.menu is None, "and the list closes"


def test_every_voice_can_be_picked_with_the_arrow_keys(make):
    combo = make()
    for value, words in VOICES[1:]:
        menu = opened(combo)
        QTest.keyClick(menu, KEY.Key_Down)  # from the voice in force to the one after it
        assert lit(menu) == words and in_view(menu, menu.activeAction())
        QTest.keyClick(menu, KEY.Key_Return)
        assert (combo.data(), combo.currentText()) == (value, words)
    menu = opened(combo)
    QTest.keyClick(menu, KEY.Key_Down)
    assert lit(menu) == VOICES[0][1] and in_view(menu, menu.activeAction()), "round to the top"


def test_page_home_end_and_enter(make):
    menu = opened(make(current="Kore"))
    QTest.keyClick(menu, KEY.Key_Return)
    assert menu.isVisible() and lit(menu) == "Kore: firm", "Enter with no row lit shows where you are"
    QTest.keyClick(menu, KEY.Key_End)
    assert lit(menu) == VOICES[-1][1] and in_view(menu, menu.activeAction())
    QTest.keyClick(menu, KEY.Key_Home)
    assert lit(menu) == VOICES[0][1] and in_view(menu, menu.activeAction())
    seen = [0]
    while seen[-1] < 30:
        QTest.keyClick(menu, KEY.Key_PageDown)
        assert in_view(menu, menu.activeAction())
        seen.append([t for _v, t in VOICES].index(lit(menu)))
        assert seen[-1] > seen[-2]
    page = int(menu._view().height()) // menu.actionGeometry(menu.actions()[0]).height()
    assert seen[1] == page - 1 and len(seen) < 10
    QTest.keyClick(menu, KEY.Key_PageUp)
    assert lit(menu) == VOICES[30 - page + 1][1]


def test_typing_jumps_to_a_row(make, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(SG.time, "monotonic", lambda: now[0])
    menu = opened(make())
    starts = [t for _v, t in VOICES if t.startswith("S")]
    for want in starts + starts[:1]:  # the same letter again: the next one, and round
        QTest.keyClicks(menu, "s")
        assert lit(menu) == want and in_view(menu, menu.activeAction())
    now[0] += 5
    QTest.keyClicks(menu, "Vi")
    assert lit(menu) == "Vindemiatrix: gentle"
    now[0] += 5
    QTest.keyClicks(menu, "alg")
    assert lit(menu) == "Algieba: smooth"
    QTest.keyClicks(menu, "en")
    assert lit(menu) == "Algenib: gravelly"
    QTest.keyClicks(menu, "zzz")
    assert lit(menu) == "Algenib: gravelly", "nothing begins with that: stay"
    assert SG._letters("Élevé") == "eleve" and SG._letters("\u200fأحمد") == SG._letters("احمد")


# --------------------------------------------------------------------------- wheel, touchpad, scroll bar, edges


def test_the_wheel_lights_the_row_that_comes_under_the_pointer(make):
    menu = opened(make())
    at = menu.pane_rect().center()
    hover(menu, at)
    before = lit(menu)
    wheel(menu, -120)
    under = menu.actionAt(at.toPoint())
    assert under.text() == lit(menu) != before
    for _ in range(30):
        wheel(menu, -120)
    assert in_view(menu, menu.actions()[-1])
    wheel(menu, 120, QPointF(3, 3))
    assert in_view(menu, menu.actions()[-1]), "the wheel over the shadow does nothing"


def test_a_touchpad_scrolls_by_small_steps(make):
    menu = opened(make())
    for _ in range(40):
        wheel(menu, -3)
    assert menu._bar.value() == pytest.approx(3 * menu._row_height() * QApplication.wheelScrollLines() / 3, abs=2)


def test_the_scroll_bar_lies_beside_the_rows_and_can_be_dragged(make):
    combo = make()
    menu = opened(combo)
    bar = menu._bar
    assert isinstance(bar, SG.GlassScrollBar) and bar.isVisible() and bar.seen == 1.0
    assert menu.childAt(bar.geometry().center()) is bar
    grab = bar.handle_rect().center().toPoint()
    QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=grab)
    QTest.mouseMove(bar, grab + QPoint(0, 2000))
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=grab + QPoint(0, 2000))
    assert bar.value() == bar.maximum() and in_view(menu, menu.actions()[-1])
    assert menu.isVisible() and combo.data() == "", "dragging picks nothing"


def test_a_row_scrolled_out_of_sight_cannot_be_hit(make):
    combo = make(current="Despina")
    pane = opened(combo).pane_rect()
    for y in (pane.top() - 20, pane.top() + 2, pane.bottom() - 2, pane.bottom() + 20):
        menu = combo.menu or opened(combo)
        at = QPointF(pane.center().x(), y)
        assert menu.actionAt(at.toPoint()) is not None, "Qt has a row there"
        hover(menu, at)
        assert lit(menu) is None
        click(menu, at)
        assert combo.data() == "Despina" and combo.menu is None, "it closes and picks nothing, as beside a short list"


@pytest.mark.parametrize("rtl", [False, True])
def test_long_names_the_dot_and_the_scroll_bar_keep_apart(app, make, rtl):
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    try:
        name = "ميكروفون خارجي طويل الاسم جدا متصل عبر البلوتوث " * 6 if rtl else "A very long microphone name " * 9
        menu = opened(make([(str(i), f"{name}{i}") for i in range(40)], "0"))
        assert menu.isRightToLeft() is rtl
        assert menu.width() <= 800
        menu.setFixedWidth(menu.width())  # it would shrink with the words taken out below

        def ink(change) -> tuple[int, int]:
            """The first and last column of pixels that ``change`` changes."""
            a = W.render(menu, 1.0).toImage()
            change()
            b = W.render(menu, 1.0).toImage()
            xs = [x for x in range(a.width()) if any(a.pixel(x, y) != b.pixel(x, y) for y in range(60, 240, 3))]
            return xs[0], xs[-1]

        bar = ink(lambda: menu._bar._set("seen", 0.0))
        dot = ink(lambda: menu.actions()[0].setChecked(False))
        words = ink(lambda: [a.setText(" ") for a in menu.actions()])
        assert (bar[1] < words[0] and words[1] < dot[0]) if rtl else (dot[1] < words[0] and words[1] < bar[0])
        row = ink(lambda: menu.setActiveAction(menu.actions()[2]))
        assert bar[1] < row[0] if rtl else row[1] < bar[0], "a lit row ends beside the scroll bar"
    finally:
        app.setLayoutDirection(Qt.LayoutDirection.LeftToRight)


# --------------------------------------------------------------------------- where it opens


def test_a_list_opens_above_its_control_when_there_is_more_room(make):
    combo = make(y=600)
    menu = opened(combo)
    pane = menu.pane_rect().toRect().translated(menu.pos())
    control = QRect(combo.mapToGlobal(QPoint(0, 0)), combo.size())
    assert pane.bottom() < control.top() + SG.FOCUS_PAD and pane.top() >= 0
    menu.hide()
    short = opened(make([("a", "A"), ("b", "B"), ("c", "C")], "a", y=700))
    pane = short.pane_rect().toRect().translated(short.pos())
    assert pane.bottom() < 700 + SG.FOCUS_PAD and short._bar is None


def test_a_short_list_is_as_it_was(make):
    combo = make([(str(i), f"Choice {i}") for i in range(5)], "2")
    menu = opened(combo)
    assert menu._bar is None and not menu._scrolls()
    assert menu.pane_rect().toRect().translated(menu.pos()).topLeft() == combo.mapToGlobal(
        QPoint(int(SG.FOCUS_PAD), combo.height() - int(SG.FOCUS_PAD) + 4))
    assert menu.height() == 5 * menu.actionGeometry(menu.actions()[0]).height() + 2 * (menu.M + menu.PAD)
    for key in (KEY.Key_End, KEY.Key_PageDown, KEY.Key_C):
        QTest.keyClick(menu, key)
        assert lit(menu) is None
    QTest.keyClick(menu, KEY.Key_Down)
    assert lit(menu) == "Choice 0"


def test_closing_a_list_leaves_the_screen_object_alone(app, make):
    """PySide ties what QWidget.screen() returns to the widget: a deleted menu took the screen object with it."""
    combo = make()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # windows of earlier tests go first
    screen = QGuiApplication.primaryScreen()
    menu = opened(combo)
    combo.hidePopup()
    QCoreApplication.sendPostedEvents(menu, QEvent.Type.DeferredDelete)
    assert not combo.findChildren(SG.GlassMenu), "the menu is gone"
    assert screen.geometry().height() == 800


# --------------------------------------------------------------------------- the other lists


def test_a_screen_reader_gets_the_list_its_rows_and_the_choice(make):
    menu = opened(make(current="Sulafat"))
    face = QAccessible.queryAccessibleInterface(menu)
    assert face.role() == QAccessible.Role.PopupMenu and face.childCount() == 31
    rows = [face.child(i) for i in range(31)]
    assert [r.text(QAccessible.Text.Name) for r in rows] == [t for _v, t in VOICES]
    assert [i for i, r in enumerate(rows) if r.state().checked] == [30]
    pane = menu.pane_rect().toRect().translated(menu.pos())
    assert pane.contains(rows[30].rect()), "it is told where the row is now, not where it was before scrolling"


def test_the_model_list_marks_and_picks_the_model_in_the_field(app):
    picker = W.ModelPicker()
    try:
        picker.resize(400, 40)
        picker.set_models([f"maker/model-{i:03}" for i in range(400)], "maker/model-250")
        got: list[str] = []
        picker.committed.connect(got.append)
        menu = opened(picker.combo)
        assert len({r.left() for r in rects(menu)}) == 1, "400 rows, one column"
        checked = [a for a in menu.actions() if a.isChecked()]
        assert [a.text() for a in checked] == ["maker/model-250"] and in_view(menu, checked[0])
        QTest.keyClick(menu, KEY.Key_Home)
        QTest.keyClick(menu, KEY.Key_Return)
        assert picker.text() == "maker/model-000" and got == ["maker/model-000"], "the first row can be picked too"
    finally:
        picker.close()
        picker.deleteLater()


def test_lighting_a_row_with_a_submenu_does_not_open_it(app):
    menu = SG.GlassMenu()
    try:
        for i in range(30):
            if i in (12, 13):
                menu.add_submenu(f"More {i}").addAction("Inside")
            else:
                menu.addAction(f"Row {i}")
        menu.popup_at(QPoint(100, 60))
        QTest.keyClicks(menu, "m")
        assert lit(menu) == "More 12"
        QTest.keyClicks(menu, "m")
        assert lit(menu) == "More 13" and in_view(menu, menu.activeAction())
        assert not any(a.menu().isVisible() for a in menu.actions() if a.menu() is not None)
    finally:
        menu.close()
        menu.deleteLater()


# --------------------------------------------------------------------------- made-up screens

SCREENS = {"1440": (2560, 1440, 48), "1080": (1920, 1080, 48), "768": (1366, 768, 40)}
SCALES = ("1", "1.25", "1.5", "1.75", "2")

ON_SCREENS = '''
import json, os, sys
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
app = QApplication([])
from voxling.ui import demo_shell, motion, shell_glass as SG, widgets as W
from voxling.ui.tray import Tray
motion.set_preference("off")
bars = json.loads(sys.argv[1])  # the taskbar's thickness on each screen
side = sys.argv[2]
def free(s):
    g, t = s.geometry(), round(bars[s.name()] / float(os.environ["QT_SCALE_FACTOR"]))
    return g.adjusted(t * (side == "left"), t * (side == "top"), -t * (side == "right"), -t * (side == "bottom"))
SG._screen_rects = lambda s: (s.geometry(), free(s))
def look(menu, area, control=None):
    rows = [menu.actionGeometry(a) for a in menu.actions() if a.isVisible()]
    rows = [r for r in rows if not r.isEmpty()]
    pane = menu.pane_rect().toRect().translated(menu.pos())
    def seen(a):
        r = menu.actionGeometry(a).translated(menu.pos())
        return pane.top() + menu.PAD <= r.top() and r.bottom() <= pane.bottom() - menu.PAD
    checked = [a for a in menu.actions() if a.isCheckable() and a.isChecked()]
    out = dict(columns=len({r.left() for r in rows}), apart=all(a.bottom() < b.top() for a, b in zip(rows, rows[1:])),
               inside=area.top() <= pane.top() and pane.bottom() <= area.bottom(), current=all(map(seen, checked)),
               shown=round(pane.height() / rows[0].height()), screen=QGuiApplication.screenAt(pane.center()).name(),
               covers=bool(control and pane.intersects(control)))
    picks = [a for a in menu.actions() if a.isVisible() and a.isEnabled() and not a.isSeparator()]
    menu.setActiveAction(picks[0])
    reached = set()
    for _ in range(len(picks) + 1):  # round to the first one, which the list may have opened below
        a = menu.activeAction()
        if seen(a): reached.add(a.text())
        QTest.keyClick(menu, Qt.Key.Key_Down)
    out["reached"] = len(reached) == len(picks)
    return out
out = []
for s in app.screens():
    g, area = s.geometry(), free(s)
    for where in ("top", "middle", "bottom", "left edge"):
        host = QWidget(); c = W.Combo(host); c.setFixedWidth(280); host.setFixedSize(280, 40)
        y = {"top": area.top() + 10, "bottom": area.bottom() - 60}.get(where, area.center().y() - 20)
        host.move(area.left() + 2 if where == "left edge" else area.center().x() - 140, y); host.show()
        for i in (0, 15, 30):
            c.set_items([(str(n), f"Voice {n}") for n in range(31)], str(i))
            c.showPopup()
            body = QRect(c.mapToGlobal(QPoint(3, 3)), c.size() - host.size() + host.size().shrunkBy(__import__("PySide6.QtCore").QtCore.QMargins(3, 3, 3, 3)))
            out.append(dict(look(c.menu, area, body), what="voices", on=s.name(), where=where, i=i))
            c.hidePopup()
        host.close()
tray = Tray(demo_shell.make_context("light", settled=True)); tray._build_menu(); tray._on_live("listening", "")
for s in app.screens():
    g = s.geometry()
    at = {"top": QPoint(g.right() - 150, g.top() + 10), "left": QPoint(g.left() + 10, g.bottom() - 100),
          "right": QPoint(g.right() - 10, g.bottom() - 100)}.get(side, QPoint(g.right() - 150, g.bottom() - 10))
    QCursor.setPos(at); tray.menu.popup(at)
    out.append(dict(look(tray.menu, g), what="tray", on=s.name(), where="tray", i=0)); tray.menu.hide()
print("RESULT" + json.dumps(out)); sys.stdout.flush(); os._exit(0)
'''


@pytest.fixture(scope="module")
def on_screens(tmp_path_factory):
    """What every scale shows, worked out at the same time."""
    running = {}
    sides = ("bottom", "top", "left", "right", "bottom")
    for scale, side in zip(SCALES, sides):
        folder = tmp_path_factory.mktemp("screens")
        x, screens = 0, []
        for name, (w, h, _bar) in SCREENS.items():
            screens.append({"name": name, "x": x, "y": 0, "width": w, "height": h})
            x += w
        (folder / "screens.json").write_text(json.dumps({"screens": screens}), encoding="utf-8")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen:configfile=screens.json", QT_SCALE_FACTOR=scale,
                   QT_SCALE_FACTOR_ROUNDING_POLICY="PassThrough", VOXLING_HOME=str(folder),
                   PYTHONPATH=str(Path(SG.__file__).resolve().parents[2]))
        running[scale] = subprocess.Popen(
            [sys.executable, "-c", textwrap.dedent(ON_SCREENS), json.dumps({n: v[2] for n, v in SCREENS.items()}), side],
            cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace")
    out = {}
    for scale, p in running.items():
        try:
            said, err = p.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            p.kill()
            said, err = p.communicate()
        line = next((ln for ln in said.splitlines() if ln.startswith("RESULT")), None)
        out[scale] = json.loads(line[6:]) if line else err[-3000:]
    return out


@pytest.mark.parametrize("scale", SCALES)
@pytest.mark.parametrize("name", list(SCREENS))
def test_lists_and_the_tray_menu_on_every_screen(on_screens, name, scale):
    found = on_screens[scale]
    assert isinstance(found, list), found
    here = [f for f in found if f["on"] == name]
    assert len(here) == 13
    for f in here:
        assert f["columns"] == 1 and f["apart"], f
        assert f["inside"] and f["screen"] == name, f
        assert f["reached"], f
        if f["what"] == "voices":
            assert f["current"], f
            assert f["shown"] >= 5, f
            assert not f["covers"] or SCREENS[name][1] / float(scale) < 600, f
