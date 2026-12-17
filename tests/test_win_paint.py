"""vayke.win.paint: a picture planned as Paint operations, reordered, and drawn through posted mouse
messages. Paint is never touched: the ribbon, the dialogs and PostMessage are fakes that record."""
from __future__ import annotations

import random
import threading

import pytest
from PIL import Image, ImageChops, ImageDraw

from vayke.win import paint
from vayke.win.paint import (MK_LBUTTON, MK_RBUTTON, WM_KEYDOWN, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,
                             WM_RBUTTONDOWN, WM_RBUTTONUP, Geometry, Op, Pace, Painter, Part)

RED, BLUE, GREEN, INK = (220, 40, 40), (40, 40, 220), (40, 180, 40), (30, 30, 40)


class Controls:
    """Paint's ribbon, recorded."""

    def __init__(self):
        self.calls: list[tuple] = []

    def tool(self, name):
        self.calls.append(("tool", name))

    def size(self, px):
        self.calls.append(("size", px))

    def colour(self, slot, rgb):
        self.calls.append(("colour", slot, rgb))


class Poster:
    """PostMessageW, recorded: (message, wParam, x, y)."""

    def __init__(self, fail_after: int | None = None):
        self.sent: list[tuple[int, int, int, int]] = []
        self.fail_after = fail_after

    def __call__(self, hwnd, msg, wparam, lparam):
        assert hwnd == 0xCA
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            return False
        self.sent.append((msg, wparam, lparam & 0xFFFF, (lparam >> 16) & 0xFFFF))
        return True

    def mouse(self):
        return [m for m in self.sent if m[0] in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN,
                                                 WM_RBUTTONUP)]


def painter(**kw) -> tuple[Painter, Controls, Poster]:
    controls, poster = Controls(), kw.pop("poster", None) or Poster()
    kw.setdefault("pace", Pace(move_s=0, area_s=0, run_s=0))
    return Painter(0xCA, controls, poster, sleep=lambda s: None, **kw), controls, poster


def strokes(sent):
    """The presses in ``sent``: [(button down message, [points while pressed])]."""
    out, current = [], None
    for msg, wparam, x, y in sent:
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
            current = (msg, [(x, y)])
        elif msg == WM_MOUSEMOVE and current is not None:
            current[1].append((x, y))
        elif msg in (WM_LBUTTONUP, WM_RBUTTONUP) and current is not None:
            out.append(current)
            current = None
    return out


# --------------------------------------------------------------------------- planning

def test_parts_become_paint_operations():
    parts = [
        Part("rect", 0, box=(10, 10, 60, 40), fill=RED, line=INK, width=3),
        Part("oval", 1, box=(100, 10, 160, 50), fill=BLUE),
        Part("poly", 2, points=[(10, 100), (60, 80), (90, 140)], fill=GREEN, line=INK, width=2),
        Part("line", 3, points=[(0, 200), (50, 210)], line=INK, width=5),
        Part("line", 4, points=[(0, 250), (80, 250)], line=RED, width=20),  # thicker than any brush
        Part("runs", 5, runs=[(300, 5, 20), (301, 6, 19)], fill=INK),
        Part("rect", 6, box=(200, 10, 201, 90), fill=GREEN),  # a hairline
    ]
    ops = paint.plan(parts, (0, 0, 400, 400))
    tools = [(op.tool, op.group) for op in ops]
    assert tools[:2] == [("rect", 0), ("brush", 0)]  # the fill, then its outline
    assert ("oval", 1) in tools and ("area", 2) in tools and ("brush", 2) in tools
    assert [op.size for op in ops if op.group == 3] == [5]
    assert {op.tool for op in ops if op.group == 4} == {"area"}  # a thick line is filled shapes
    assert [op.tool for op in ops if op.group == 5] == ["pencil"]
    assert [(op.tool, op.size) for op in ops if op.group == 6] == [("brush", 1)]
    rect = ops[0]
    assert rect.colour == RED and rect.path == [(10, 10), (60, 40)]
    outline = ops[1]
    assert outline.colour == INK and outline.path[0] == outline.path[-1]  # a closed ring
    assert outline.size == 3


def test_every_point_stays_inside_the_area_it_is_drawn_in():
    area = (50, 30, 200, 100)
    parts = [Part("poly", 0, points=[(-40, -40), (500, 20), (90, 400)], fill=RED, line=INK, width=3),
             Part("line", 1, points=[(-100, 50), (900, 50)], line=BLUE, width=4),
             Part("rect", 2, box=(-20, -20, 900, 900), fill=GREEN),
             Part("runs", 3, runs=[(-5, 0, 10), (10, -50, 500), (150, 0, 10)], fill=INK)]
    ops = paint.plan(parts, area)
    assert ops
    for op in ops:
        pts = op.path + [(x, y) for y, x1, x2 in op.runs for x in (x1, x2)]
        assert all(50 <= x <= 249 and 30 <= y <= 129 for x, y in pts), op
    rows = [op for op in ops if op.tool == "pencil"][0].runs
    assert rows == [(40, 50, 249)]  # the rows above and below the area are left out


def test_brush_sizes_are_paints_nearest():
    assert [paint.brush_size(w) for w in (0.5, 1.9, 2.2, 3.9, 4.5, 6.4, 7, 9)] == [1, 1, 3, 3, 5, 5, 8, 8]


def test_near_colours_are_merged_into_the_one_used_most():
    ops = [Op("area", (100, 100, 100), [(0, 0)]), Op("area", (100, 100, 100), [(0, 0)]),
           Op("area", (108, 95, 100), [(0, 0)]), Op("area", (200, 100, 100), [(0, 0)])]
    assert paint.merge_colours(ops, tolerance=10) == 2
    assert [op.colour for op in ops] == [(100, 100, 100)] * 3 + [(200, 100, 100)]


# --------------------------------------------------------------------------- the order

def rect_op(colour, x, y, w=20, h=20, tool="area"):
    return Op(tool, colour, [(x, y), (x + w, y), (x + w, y + h), (x, y + h)], bbox=(x, y, x + w, y + h))


def colour_changes(ops):
    state, n = paint._State(), 0
    for op in ops:
        n += paint._needs(op, state)[0]
        paint._apply(op, state)
    return n


def sim(ops, size=(400, 400)):
    img = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(img)
    for op in ops:
        d.polygon(op.path, fill=op.colour)
    return img


def test_overlapping_parts_keep_their_order_and_colours_are_drawn_together():
    a, b = rect_op(RED, 0, 0), rect_op(BLUE, 10, 10)  # b covers part of a
    c, d = rect_op(RED, 100, 100), rect_op(BLUE, 200, 200)  # alone
    out = paint.schedule([a, b, c, d])
    assert out.index(a) < out.index(b)
    assert [op.colour for op in out] == [RED, RED, BLUE, BLUE]
    assert colour_changes(out) == 2 < colour_changes([a, b, c, d])


def test_the_new_order_draws_the_same_picture():
    rng = random.Random(7)
    colours = [RED, BLUE, GREEN, INK, (250, 200, 40)]
    ops = [rect_op(rng.choice(colours), rng.randrange(0, 360), rng.randrange(0, 360), rng.randrange(5, 60),
                   rng.randrange(5, 60)) for _ in range(150)]
    out = paint.schedule(ops)
    assert sorted(map(id, out)) == sorted(map(id, ops))
    pos = {id(op): i for i, op in enumerate(out)}
    for i, a in enumerate(ops):  # every overlapping pair in its first order
        for b in ops[i + 1:]:
            if a.bbox[0] <= b.bbox[2] and a.bbox[2] >= b.bbox[0] and a.bbox[1] <= b.bbox[3] and a.bbox[3] >= b.bbox[1]:
                assert pos[id(a)] < pos[id(b)]
    assert ImageChops.difference(sim(ops), sim(out)).getbbox() is None
    assert colour_changes(out) < colour_changes(ops)


# --------------------------------------------------------------------------- the mouse messages

def test_a_brush_stroke_is_press_moves_with_the_button_flag_and_let_go():
    p, controls, poster = painter(geometry=Geometry(5, 7, 1.0))
    p.draw(Op("brush", RED, [(0, 0), (30, 0), (30, 4)], size=3))
    assert controls.calls == [("tool", "brush"), ("size", 3), ("colour", 1, RED)]
    sent = poster.sent
    assert sent[0] == (WM_MOUSEMOVE, 0, 5, 7)  # to the start, no button
    assert sent[1] == (WM_LBUTTONDOWN, MK_LBUTTON, 5, 7)
    moves = sent[2:-1]
    assert moves and all(m[0] == WM_MOUSEMOVE and m[1] == MK_LBUTTON for m in moves)
    assert sent[-1] == (WM_LBUTTONUP, 0, 35, 11)
    xs = [5] + [m[2] for m in moves]
    assert max(b - a for a, b in zip(xs, xs[1:])) <= 10  # long moves are cut into steps
    assert p._held is None


def test_zoom_and_offset_put_points_where_paint_shows_them():
    assert Geometry(5, 5, 1.0).client((0, 0)) == (5, 5)
    assert Geometry(10, 20, 0.5).client((100, 40)) == (60, 40)
    x, y = Geometry(10, 20, 2.0).client((3, 4))
    assert 16 <= x <= 17 and 28 <= y <= 29  # the middle of the magnified pixel
    p, _, poster = painter(geometry=Geometry(10, 20, 0.5))
    p.draw(Op("brush", RED, [(100, 40), (100, 40)], size=1))
    assert poster.sent[1][2:] == (60, 40)


def test_colours_are_only_set_when_they_change_and_either_button_is_used():
    p, controls, poster = painter()
    p.draw(Op("brush", RED, [(0, 0), (9, 0)], size=1))
    p.draw(Op("area", BLUE, [(0, 0), (20, 0), (20, 20)]))
    p.draw(Op("brush", BLUE, [(0, 0), (9, 0)], size=1))  # blue is Color 2: the right button
    p.draw(Op("brush", RED, [(0, 0), (9, 0)], size=1))  # red is still Color 1
    colours = [c for c in controls.calls if c[0] == "colour"]
    assert colours == [("colour", 1, RED), ("colour", 2, BLUE)]
    downs = [s[0] for s in strokes(poster.sent)]
    assert downs == [WM_LBUTTONDOWN, WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_LBUTTONDOWN]
    right = [m for m in poster.sent if m[0] == WM_MOUSEMOVE and m[1] == MK_RBUTTON]
    assert right and poster.sent.count((WM_RBUTTONUP, 0, 14, 5)) == 1


def test_a_filled_shape_is_a_free_form_selection_then_delete():
    p, controls, poster = painter()
    p.draw(Op("area", GREEN, [(0, 0), (40, 0), (40, 30), (0, 30)]))
    assert controls.calls == [("tool", "area"), ("colour", 2, GREEN)]  # Delete fills with Color 2
    (down, pts), = strokes(poster.sent)
    assert down == WM_LBUTTONDOWN and pts[0] == pts[-1] == (5, 5)  # around and back to the start
    assert {(45, 5), (45, 35), (5, 35)} <= set(pts)
    assert poster.sent[-2][:2] == (WM_KEYDOWN, paint.VK_DELETE) and poster.sent[-1][0] == paint.WM_KEYUP


def test_rectangles_are_settled_with_a_click_well_away_from_them():
    p, controls, poster = painter(bounds=(400, 300))
    p.draw(Op("rect", RED, [(10, 10), (50, 40)]))
    (_, drag), (_, click) = strokes(poster.sent)
    assert drag[0] == (15, 15) and drag[-1] == (56, 46)  # to one past the far corner: Paint stops short
    assert click == [(403, 303)]  # the far corner of the picture: draws nothing, ends the editing
    p.draw(Op("rect", BLUE, [(0, 0), (399, 299)]))  # covers everything: no room to click, choose a tool
    assert controls.calls[-1] == ("tool", "pencil") and p.state.tool == "pencil"
    p.draw(Op("rect", GREEN, [(5, 5), (9, 9)]))
    assert ("tool", "rect") in controls.calls[-3:]


def test_text_rows_are_drawn_with_the_pencil():
    p, controls, poster = painter()
    p.draw(Op("pencil", INK, runs=[(10, 0, 5), (11, 2, 2)], size=1))
    assert controls.calls == [("tool", "pencil"), ("size", 1), ("colour", 1, INK)]
    assert [s[1] for s in strokes(poster.sent)] == [[(5, 15), (10, 15)], [(7, 16)]]


# --------------------------------------------------------------------------- stopping

def test_stopping_in_the_middle_of_a_stroke_lets_go_of_the_button():
    stop = threading.Event()
    moves = []

    def sleep(_s):
        moves.append(1)
        if len(moves) == 5:
            stop.set()

    p = Painter(0xCA, Controls(), poster := Poster(), stop=stop, sleep=sleep, pace=Pace(move_s=0.001, step_px=2))
    with pytest.raises(paint.Stopped):
        p.run([Op("brush", RED, [(0, 0), (500, 0)], size=3), Op("brush", BLUE, [(0, 9), (9, 9)], size=3)])
    assert poster.sent[-1][0] == WM_LBUTTONUP  # let go, where it stopped
    assert poster.sent[-1][2] == poster.sent[-2][2] < 100
    assert sum(1 for m in poster.sent if m[0] == WM_LBUTTONDOWN) == 1 and p.done == 0
    p.release()  # again: nothing more is sent
    assert poster.sent[-1][0] == WM_LBUTTONUP and len([m for m in poster.sent if m[0] == WM_LBUTTONUP]) == 1


def test_a_stop_before_a_stroke_sends_nothing():
    stop = threading.Event()
    stop.set()
    p, controls, poster = painter(stop=stop)
    with pytest.raises(paint.Stopped):
        p.run([Op("brush", RED, [(0, 0), (50, 0)], size=3)])
    assert poster.sent == [] and controls.calls == []


def test_a_closed_paint_ends_the_drawing_with_the_button_let_go():
    poster = Poster(fail_after=4)
    p, _, _ = painter(poster=poster)
    with pytest.raises(paint.PaintError, match="stopped taking input"):
        p.run([Op("brush", RED, [(0, 0), (200, 0)], size=3)])
    assert p._held is None


def test_long_drawings_are_sped_up_to_fit_the_time():
    ops = [Op("brush", RED, [(0, 0), (1000, 0)], size=3) for _ in range(100)]
    slow = Pace(move_s=0.004, step_px=10)
    fast = paint._paced(ops, slow, 1.0, budget_s=20)
    assert fast.move_s < slow.move_s and fast.move_s >= slow.move_s / 4
    assert paint._paced(ops[:2], slow, 1.0, budget_s=20) is slow


# --------------------------------------------------------------------------- the whole job, with fakes

class FakeRibbon:
    """Paint's ribbon for ``run_live``: a canvas of ``size``, everything recorded."""

    def __init__(self, win, size=(768, 432)):
        self.win, self.canvas, self.calls, self.area_mode, self._found = win, size, [], "", {}

    def element(self, name, part=0):
        return name

    def press(self, element):
        self.calls.append(("press", element))

    def choose(self, button, item, part=0):
        self.calls.append(("choose", button, item))

    def tool(self, name):
        self.calls.append(("tool", name))

    def size(self, px):
        self.calls.append(("size", px))

    def colour(self, slot, rgb):
        self.calls.append(("colour", slot, rgb))

    def canvas_size(self):
        return self.canvas

    def zoom(self):
        return 1.0

    def zoom_out(self):
        return False

    def probe(self, at):
        return (at[0] - 5, at[1] - 5)

    def resize(self, w, h):
        self.calls.append(("resize", w, h))
        self.canvas = (w, h)


@pytest.fixture
def fake_paint(monkeypatch):
    win = paint.PaintWindow(0x100, 4242, 0xCA, 0x300)
    state = {"ribbon": None, "poster": Poster(), "blank": (255, 255, 255), "found": win, "started": None}

    def ribbon(w):
        state["ribbon"] = FakeRibbon(w)
        return state["ribbon"]

    monkeypatch.setattr(paint, "Ribbon", ribbon)
    monkeypatch.setattr(paint, "find_paint", lambda: state["found"])
    monkeypatch.setattr(paint, "start_paint", lambda program: state["started"])
    monkeypatch.setattr(paint, "classic", lambda h: win if h == 0x100 else None)
    monkeypatch.setattr(paint, "post_message", state["poster"])
    monkeypatch.setattr(paint, "_blank", lambda w, geo, size: state["blank"])
    monkeypatch.setattr(paint, "_rect", lambda h, client=False: (0, 0, 1500, 800))
    monkeypatch.setattr(paint, "_u", lambda: type("U", (), {"IsIconic": staticmethod(lambda h: False)})())
    return state


def car_parts(w, h):
    return [Part("rect", 0, box=(0, h * 0.6, w, h), fill=(80, 80, 90)),
            Part("poly", 1, points=[(w * 0.2, h * 0.5), (w * 0.8, h * 0.5), (w * 0.7, h * 0.8)], fill=RED,
                 line=INK, width=3)], (200, 220, 255)


def test_a_blank_canvas_is_resized_to_the_picture_and_drawn_on(fake_paint):
    report = paint.run_live((1600, 1000), car_parts, program="", stop=threading.Event(), pace=Pace(0, 10, 0))
    assert report.ok and report.resized and not report.started, report
    calls = fake_paint["ribbon"].calls
    resize = [c for c in calls if c[0] == "resize"][0]
    assert abs(resize[1] / resize[2] - 1.6) < 0.01 and resize[1] <= 1600  # the picture's proportions, fitting
    assert report.area == (0, 0, resize[1], resize[2]) and report.done == report.ops >= 4
    assert ("choose", "Fill", "Solid color") in calls and ("choose", "Outline", "No outline") in calls
    sent = fake_paint["poster"].sent
    downs = sum(1 for m in sent if m[0] in (WM_LBUTTONDOWN, WM_RBUTTONDOWN))
    ups = sum(1 for m in sent if m[0] in (WM_LBUTTONUP, WM_RBUTTONUP))
    assert downs == ups > 0  # every press let go of
    assert all(5 <= m[2] <= 5 + resize[1] and 5 <= m[3] <= 5 + resize[2] for m in sent if m[0] == WM_MOUSEMOVE)
    assert ("colour", 2, (200, 220, 255)) in calls  # the picture's background was painted first


def test_a_picture_already_in_paint_gets_the_drawing_fitted_inside_it(fake_paint):
    fake_paint["blank"] = None
    report = paint.run_live((1000, 1000), car_parts, program="", stop=threading.Event(), pace=Pace(0, 10, 0))
    assert report.ok and not report.resized and report.canvas == (768, 432)
    assert report.area == ((768 - 432) // 2, 0, 432, 432)
    assert not [c for c in fake_paint["ribbon"].calls if c[0] == "resize"]


def test_no_classic_paint_is_reported_for_the_fallback(fake_paint):
    fake_paint["found"] = None
    report = paint.run_live((100, 100), car_parts, program="", stop=threading.Event())
    assert not report.ok and "not on this PC" in report.reason
    report = paint.run_live((100, 100), car_parts, program=r"C:\Windows\System32\mspaint.exe",
                            stop=threading.Event())
    assert not report.ok and "Windows 11" in report.reason and fake_paint["poster"].sent == []
    report = paint.run_live((100, 100), car_parts, program="", stop=threading.Event(), hwnd=0x999)
    assert not report.ok and "not classic Paint" in report.reason


def test_a_missing_ribbon_control_is_reported_for_the_fallback(fake_paint, monkeypatch):
    def missing(self, name, part=0):
        raise paint.PaintError(f'Paint\'s "{name}" control could not be found')

    monkeypatch.setattr(FakeRibbon, "element", missing)
    report = paint.run_live((100, 100), car_parts, program="", stop=threading.Event())
    assert not report.ok and "Home tab" in report.reason


def test_a_stop_before_drawing_draws_nothing(fake_paint):
    stop = threading.Event()
    stop.set()
    report = paint.run_live((100, 100), car_parts, program="", stop=stop)
    assert report.stopped and not report.ok and report.done == 0
    assert fake_paint["poster"].sent == []
