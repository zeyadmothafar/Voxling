"""voxling.win.paint: a picture planned as Paint operations, reordered, and drawn through posted mouse
messages. Paint is never touched: the ribbon, the dialogs and PostMessage are fakes that record."""
from __future__ import annotations

import random
import threading

import pytest
from PIL import Image, ImageChops, ImageDraw

from voxling.win import paint
from voxling.win.paint import (MK_LBUTTON, MK_RBUTTON, WM_KEYDOWN, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,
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
    # The tool is chosen again last: on a busy PC a menu's choice can arrive late and win over a tool chosen before it.
    assert controls.calls == [("tool", "brush"), ("size", 3), ("colour", 1, RED), ("tool", "brush")]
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


def test_the_tool_is_chosen_again_only_after_a_new_colour_or_size():
    p, controls, _ = painter()
    p.draw(Op("brush", RED, [(0, 0), (9, 0)], size=3))
    controls.calls.clear()
    p.draw(Op("brush", RED, [(0, 9), (9, 9)], size=3))
    assert controls.calls == []  # nothing new: nothing is chosen at all
    p.draw(Op("brush", RED, [(0, 9), (9, 9)], size=5))
    assert controls.calls == [("size", 5), ("tool", "brush")]
    controls.calls.clear()
    p.draw(Op("rect", RED, [(10, 10), (50, 40)]))  # another tool, the colour is set already: chosen once
    assert controls.calls.count(("tool", "rect")) == 1


def test_a_filled_shape_is_a_free_form_selection_then_delete():
    p, controls, poster = painter()
    p.draw(Op("area", GREEN, [(0, 0), (40, 0), (40, 30), (0, 30)]))
    # Delete fills with Color 2; after the colour's dialog the tool is chosen again (see the brush stroke above)
    assert controls.calls == [("tool", "area"), ("colour", 2, GREEN), ("tool", "area")]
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
    assert controls.calls == [("tool", "pencil"), ("size", 1), ("colour", 1, INK), ("tool", "pencil")]  # again, last
    assert [s[1] for s in strokes(poster.sent)] == [[(5, 15), (10, 15)], [(7, 16)]]


# --------------------------------------------------------------------------- no line from one part to the next
# 31 Dec 2026: while four small flowers were drawn, long thin dark lines fanned out over the lawn from one to the others.
# In a real Paint one mouse move at the resting pointer's place in the middle of a stroke draws just that. Windows gives
# a window such moves by itself (a menu, a dialog or the orb changes under the pointer), but only once the window has no
# posted messages left: so when Voxling waits with the button down.

HOUSE_AND_FLOWERS = {"width": 960, "height": 600, "shapes": [
    {"type": "sky"}, {"type": "ground", "y": 600}, {"type": "sun", "x": 800, "y": 40, "width": 100, "height": 100},
    {"type": "cloud", "x": 90, "y": 60, "width": 160, "height": 90}, {"type": "cloud", "x": 560, "y": 50, "width": 160, "height": 90},
    {"type": "house", "x": 340, "y": 250, "width": 300, "height": 400}, {"type": "tree", "x": 80, "y": 280, "width": 150, "height": 380},
    {"type": "tree", "x": 760, "y": 280, "width": 150, "height": 380}, {"type": "line", "points": [[0, 700], [1000, 700]], "color": "#335522", "line_width": 2},
    *({"type": "line", "points": [[x, 790], [x, 900]], "color": "#2F7A33", "line_width": 3} for x in (200, 330, 660, 790)),
    *({"type": "circle", "x": x, "y": 780, "radius": 6, "fill": c, "outline": "#222222", "line_width": 1}
      for x, c in ((200, "red"), (330, "yellow"), (660, "purple"), (790, "orange"))),
    *({"type": "flower", "x": x, "y": 720, "width": 60, "height": 200, "color": c}
      for x, c in ((120, "red"), (260, "yellow"), (720, "purple"), (860, "orange")))]}
SMALL_PARTS = [Part("line", 0, [(20, 20), (20, 60)], line=GREEN, width=3), Part("line", 1, [(200, 40)], line=RED, width=3),
               Part("line", 2, [(300, 50), (301, 50)], line=RED, width=1), Part("poly", 3, [(50, 150), (52, 150), (51, 151)], fill=BLUE),
               Part("poly", 4, [(100, 150), (100, 150)], line=INK, width=1), Part("oval", 5, box=(200, 150, 212, 162), fill=RED, line=INK, width=1),
               Part("rect", 6, box=(300, 150, 301, 190), fill=GREEN), Part("line", 7, [(20, 250), (180, 252), (330, 210)], line=INK, width=5),
               Part("line", 8, [(20, 300), (330, 300)], line=BLUE, width=14), Part("runs", 9, runs=[(330, 20, 25), (331, 20, 20)], fill=INK)]


def pictures():
    from voxling.skills import draw

    traced = draw.trace(draw.normalize({**HOUSE_AND_FLOWERS, "shapes": [dict(x) for x in HOUSE_AND_FLOWERS["shapes"]]}), (960, 600))
    return {"the house with flowers": (traced.parts, (960, 600)), "small parts": (SMALL_PARTS, (400, 340))}


class RestingPointer(Poster):
    """A Paint with the real pointer resting over it: whenever Voxling waits, Windows gives it one move at the pointer.
    ``joined``: the points of a stroke that were pulled to the pointer."""

    AT = (77, 88)

    def __init__(self):
        super().__init__()
        self.down, self.joined, self.waits = None, [], 0

    def __call__(self, hwnd, msg, wparam, lparam):
        at = (lparam & 0xFFFF, (lparam >> 16) & 0xFFFF)
        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
            assert self.down is None, "pressed while it is still down"
            self.down = at
        elif msg in (WM_LBUTTONUP, WM_RBUTTONUP):
            self.down = None
        return super().__call__(hwnd, msg, wparam, lparam)

    def wait(self, _seconds):
        self.waits += 1
        if self.down is not None:
            self.joined.append(self.down)


@pytest.mark.parametrize("which", ["the house with flowers", "small parts"])
def test_no_stroke_ever_joins_two_parts(which):
    parts, size = pictures()[which]
    ops = paint.schedule(paint.plan(parts, (0, 0, *size)))
    assert len({op.tool for op in ops}) >= 3 and len({op.colour for op in ops}) >= 4
    poster, controls = RestingPointer(), Controls()
    menus = []  # was the button down while a menu, a tool or a colour was chosen?
    for name in ("tool", "size", "colour"):
        real = getattr(controls, name)
        setattr(controls, name, lambda *a, _real=real: (menus.append(poster.down), _real(*a)))
    p = Painter(0xCA, controls, poster, sleep=poster.wait, bounds=size)
    for op in ops:
        start = len(poster.sent)
        p.draw(op)
        assert poster.down is None  # let go before the next part
        mine = poster.sent[start:]
        # Every move without a press has no button in it, and comes right before a press at the same place.
        for a, b in zip(mine, mine[1:]):
            if a[0] == WM_MOUSEMOVE and a[1] == 0:
                assert b[0] in (WM_LBUTTONDOWN, WM_RBUTTONDOWN) and b[2:] == a[2:]
            if b[0] == WM_MOUSEMOVE and b[1]:
                assert a[0] in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_RBUTTONDOWN) and a[1] == b[1]
        firsts = [(op.runs[0][1], op.runs[0][0])] if op.runs else [op.path[0]]
        presses = [points for _down, points in strokes(mine)]
        assert presses[0][0] == Geometry().client(firsts[0])  # it starts with a press of its own, at its own first point
        if op.tool in ("brush", "area", "pencil"):  # and no point it goes through lies outside the part
            x1, y1, x2, y2 = op.bbox
            for x, y in (q for points in presses for q in points):
                assert x1 <= x - paint.CANVAS_MARGIN <= x2 and y1 <= y - paint.CANVAS_MARGIN <= y2
    assert poster.waits > len(ops) // 3 and poster.joined == []  # it waits, and never with the button down
    assert menus and set(menus) == {None}


def test_a_long_line_is_drawn_in_pieces_that_meet():
    p, _, poster = painter(pace=Pace(move_s=0.001))
    p.draw(Op("brush", RED, [(0, 0), (300, 0), (300, 200)], size=3))
    pieces = [points for _down, points in strokes(poster.sent)]
    assert len(pieces) > 5 and all(len(points) <= paint.STROKE_MOVES + 1 for points in pieces)
    assert all(a[-1] == b[0] for a, b in zip(pieces, pieces[1:]))  # each goes on where the last one ended
    assert pieces[0][0] == (5, 5) and pieces[-1][-1] == (305, 205)
    for op in (Op("area", RED, [(0, 0), (300, 0), (300, 200)]), Op("rect", RED, [(0, 0), (300, 200)])):
        poster.sent.clear()
        p.draw(op)  # a selection and a shape are one drag, whatever their size
        assert len([1 for _down, points in strokes(poster.sent) if len(points) > 1]) == 1


def test_the_time_a_line_takes_is_kept():
    waited = []
    p = Painter(0xCA, Controls(), Poster(), sleep=waited.append, pace=Pace(move_s=0.004, step_px=10))
    p.draw(Op("brush", RED, [(0, 0), (600, 0)], size=3))
    assert abs(sum(waited) - 60 * 0.004) < 1e-9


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
    downs, ups = ([m for m in poster.sent if m[0] == what] for what in (WM_LBUTTONDOWN, WM_LBUTTONUP))
    assert len(downs) == len(ups) == 5 and p.done == 0  # five pieces of the line, each let go of
    sent = len(poster.sent)
    p.release()  # again: nothing more is sent
    assert len(poster.sent) == sent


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
    monkeypatch.setattr(paint, "start_paint", lambda program, **kw: state["started"])
    monkeypatch.setattr(paint, "classic", lambda h: win if h == 0x100 else None)
    monkeypatch.setattr(paint, "post_message", state["poster"])
    monkeypatch.setattr(paint, "_blank", lambda w, geo, size: state["blank"])
    monkeypatch.setattr(paint, "_rect", lambda h, client=False: (0, 0, 1500, 800))
    monkeypatch.setattr(paint, "_u", lambda: type("U", (), {"IsIconic": staticmethod(lambda h: False)})())
    monkeypatch.setattr(paint, "_last_input", lambda: 0)  # the user never touches the real mouse here
    monkeypatch.setattr(paint, "_cursor", lambda: (0, 0))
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


# --------------------------------------------------------------------------- audit H3: the right Paint window

import time  # noqa: E402
from types import SimpleNamespace  # noqa: E402


class FakeShell:
    """voxling.win.shell's window facts, per window (the pid of each fake window is its hwnd)."""

    def __init__(self, facts):
        self.facts = facts

    def _cloaked(self, L, h):
        return self.facts[h].get("cloaked", False)

    def _is_own(self, L, h):
        return self.facts[h].get("own", False)

    def _process_facts(self, L, pid):
        return self.facts[pid].get("app", "mspaint"), self.facts[pid].get("elevated", False)


@pytest.fixture
def paint_windows(monkeypatch):
    """Six classic Paint windows, front to back; only the last one can be drawn in."""
    from voxling.win import shell

    facts = {1: {"elevated": True}, 2: {"own": True}, 3: {"app": "notpaint"}, 4: {"minimised": True},
             5: {"cloaked": True}, 6: {}}
    user32 = SimpleNamespace(GetForegroundWindow=lambda: 1, IsWindowVisible=lambda h: True,
                             IsIconic=lambda h: facts[h].get("minimised", False))
    monkeypatch.setattr(paint, "_u", lambda: user32)
    monkeypatch.setattr(paint, "_windows", lambda parent=None: list(facts))
    monkeypatch.setattr(paint, "_class", lambda h: "MSPaintApp")
    monkeypatch.setattr(paint, "_pid", lambda h: h)
    monkeypatch.setattr(paint, "classic", lambda h: paint.PaintWindow(h, h, h + 100, 0) if h in facts else None)
    monkeypatch.setattr(paint, "_shell", lambda: FakeShell(facts))
    monkeypatch.setattr(shell, "_api", lambda: object())
    return facts


def test_find_paint_skips_windows_it_cannot_draw_in(paint_windows):
    """Elevated (UIPI drops its input), Voxling's own, not mspaint.exe, minimised, on another desktop."""
    win = paint.find_paint()
    assert win is not None and win.hwnd == 6
    assert [h for h in paint_windows if paint.drivable(h)] == [6]
    assert paint.drivable(4, minimised_ok=True)  # a window asked for by name may be restored


def test_a_named_paint_window_that_cannot_be_driven_is_refused(paint_windows, monkeypatch):
    monkeypatch.setattr(paint, "_com_start", lambda: False)
    report = paint.run_live((100, 100), car_parts, program="", stop=threading.Event(), hwnd=1)
    assert not report.ok and "administrator" in report.reason


# --------------------------------------------------------------------------- audit H3: the user takes over

def test_the_users_own_input_is_noticed_but_a_nudge_of_the_mouse_is_not():
    tick, pos = [100], [(50, 50)]
    watch = paint.InputWatch(tolerance_px=6, last_input=lambda: tick[0], cursor=lambda: pos[0])
    watch.arm()
    assert not watch()
    tick[0], pos[0] = 101, (52, 51)  # the mouse nudged
    assert not watch()
    tick[0] = 102  # input, the pointer where it was: a key, a click or the wheel
    assert watch()
    watch.arm()
    tick[0], pos[0] = 103, (90, 51)  # the mouse moved away
    assert watch()


def test_the_user_taking_over_stops_the_stroke_and_lets_go_of_the_button():
    checks = [0]

    def took_over():
        checks[0] += 1
        return checks[0] > 5

    p, controls, poster = painter(interrupted=took_over)
    with pytest.raises(paint.TookOver):
        p.run([Op("brush", RED, [(0, 0), (500, 0)], size=3), Op("brush", BLUE, [(0, 9), (9, 9)], size=3)])
    assert poster.sent[-1][0] == WM_LBUTTONUP and p._held is None and p.done == 0


def test_run_live_stops_and_says_so_when_the_user_takes_over(fake_paint, monkeypatch):
    tick = [0]
    monkeypatch.setattr(paint, "_last_input", lambda: tick[0])
    monkeypatch.setattr(paint, "_cursor", lambda: (10, 10))

    def activate(hwnd):  # bringing Paint to the front injects input of Voxling's own: not the user
        tick[0] += 1

    report = paint.run_live((400, 300), car_parts, program="", stop=threading.Event(), pace=Pace(0, 10, 0),
                            activate=activate)
    assert report.ok, report
    poster = fake_paint["poster"]
    poster.sent.clear()
    real = poster.__call__

    def post_then_key(hwnd, msg, wparam, lp):  # the user presses a key part way
        if len(poster.sent) == 12:
            tick[0] += 1
        return real(hwnd, msg, wparam, lp)

    monkeypatch.setattr(paint, "post_message", post_then_key)
    report = paint.run_live((400, 300), car_parts, program="", stop=threading.Event(), pace=Pace(0, 10, 0),
                            activate=activate)
    assert not report.ok and report.stopped and report.took_over and "took over" in report.reason
    assert report.done < report.ops
    downs = sum(1 for m in poster.sent if m[0] in (WM_LBUTTONDOWN, WM_RBUTTONDOWN))
    ups = sum(1 for m in poster.sent if m[0] in (WM_LBUTTONUP, WM_RBUTTONUP))
    assert downs == ups  # the button let go of


# --------------------------------------------------------------------------- audit H3: stopping while setting up

@pytest.mark.parametrize("when", ["canvas_size", "choose", "resize"])
def test_a_stop_while_paint_is_being_set_up_goes_no_further(fake_paint, monkeypatch, when):
    stop = threading.Event()
    real = getattr(FakeRibbon, when)

    def then_stop(self, *a, **kw):
        out = real(self, *a, **kw)
        self.calls.append(("stopped here",))
        stop.set()
        return out

    monkeypatch.setattr(FakeRibbon, when, then_stop)
    report = paint.run_live((1600, 1000), car_parts, program="", stop=stop, pace=Pace(0, 10, 0))
    assert report.stopped and not report.ok
    calls = fake_paint["ribbon"].calls
    assert calls.index(("stopped here",)) == len(calls) - 1, calls  # nothing done in Paint after the stop
    assert fake_paint["poster"].sent == []


def test_a_stop_while_paint_starts_stops_waiting_for_it(monkeypatch):
    class Proc:
        pid, returncode = 77, None

        def poll(self):
            return None

    monkeypatch.setattr(paint.subprocess, "Popen", lambda *a, **kw: Proc())
    monkeypatch.setattr(paint, "_windows", lambda parent=None: [])
    monkeypatch.setattr(paint, "_u", lambda: SimpleNamespace(AllowSetForegroundWindow=lambda pid: True))
    stop = threading.Event()
    timer = threading.Timer(0.1, stop.set)
    timer.start()
    t0 = time.monotonic()
    assert paint.start_paint("mspaint.exe", timeout=10, stop=stop) is None
    assert time.monotonic() - t0 < 2
    timer.cancel()


# --------------------------------------------------------------------------- audit H3: dialogs and hung Paint

class FakeUser32:
    """Paint's Edit colors / Resize dialog (0x500, at 300, 200 on the screen), recorded."""

    def __init__(self, closes=True, hangs=False):
        self.calls: list[tuple] = []
        self.open = {0x500}
        self.closes, self.hangs = closes, hangs

    def IsWindowVisible(self, h):  # noqa: N802
        return h in self.open

    def IsWindow(self, h):  # noqa: N802
        return h in self.open

    def GetDlgItem(self, h, cid):  # noqa: N802
        return 0x600 + cid if h == 0x500 else 0

    def GetSystemMetrics(self, i):  # noqa: N802
        return {76: 0, 77: 0, 78: 1920, 79: 1080}.get(i, 0)

    def SetWindowPos(self, h, after, x, y, cx, cy, flags):  # noqa: N802
        self.calls.append(("pos", h, x, y))
        return True

    def PostMessageW(self, h, msg, wparam, lp):  # noqa: N802
        self.calls.append(("post", h, msg, wparam))
        if msg == paint.WM_COMMAND and self.closes and not self.hangs:
            self.open.discard(h)
        return True

    def SendMessageW(self, h, msg, wparam, lp):  # noqa: N802
        self.calls.append(("send", msg))
        return 0

    def SendMessageTimeoutW(self, h, msg, wparam, lp, flags, timeout, result):  # noqa: N802
        self.calls.append(("send_timeout", msg, flags, timeout))
        if self.hangs and h != 0x100:
            return 0
        return 1


@pytest.fixture
def dialog(monkeypatch):
    def make(**kw):
        user32 = FakeUser32(**kw)
        monkeypatch.setattr(paint, "_u", lambda: user32)
        monkeypatch.setattr(paint, "_windows", lambda parent=None: [0x500])
        monkeypatch.setattr(paint, "_class", lambda h: "#32770")
        monkeypatch.setattr(paint, "_pid", lambda h: 4242)
        monkeypatch.setattr(paint, "_rect", lambda h, client=False: (300, 200, 700, 600))
        ribbon = object.__new__(paint.Ribbon)  # no UI Automation: the ribbon's buttons do nothing
        ribbon.win, ribbon.wait = paint.PaintWindow(0x100, 4242, 0xCA, 0), 0.05
        ribbon.element = lambda name, part=0: name
        ribbon.press = lambda element: None
        return ribbon, user32
    return make


def test_colours_are_typed_with_a_timeout_and_the_dialog_is_closed(dialog):
    ribbon, user32 = dialog()
    ribbon.colour(1, (10, 20, 30))
    assert not [c for c in user32.calls if c[0] == "send"]  # never a SendMessage that can wait forever
    typed = [c for c in user32.calls if c[0] == "send_timeout" and c[1] == paint.WM_SETTEXT]
    assert len(typed) == 3 and all(c[2] & 0x0002 and 0 < c[3] <= 5000 for c in typed)  # SMTO_ABORTIFHUNG
    assert ("post", 0x500, paint.WM_COMMAND, paint.IDOK) in user32.calls and 0x500 not in user32.open


def test_a_hung_paint_never_freezes_voxling_and_its_dialog_comes_back_on_screen(dialog):
    ribbon, user32 = dialog(hangs=True)
    with pytest.raises(paint.PaintError):
        ribbon.colour(1, (10, 20, 30))
    assert ("post", 0x500, paint.WM_COMMAND, paint.IDOK) not in user32.calls  # half-typed colour not taken
    assert ("post", 0x500, paint.WM_COMMAND, 2) in user32.calls  # Cancel
    moves = [c for c in user32.calls if c[0] == "pos"]
    assert moves[0][2] > 1920 and moves[-1][2:] == (300, 200)  # off the screen while typing, then back


def test_a_dialog_that_will_not_close_is_put_back_on_screen(dialog):
    ribbon, user32 = dialog(closes=False)
    with pytest.raises(paint.PaintError, match="did not close"):
        ribbon.resize(800, 600)
    assert not [c for c in user32.calls if c[0] == "send"]
    moves = [c for c in user32.calls if c[0] == "pos"]
    assert moves[-1][2:] == (300, 200)


# --------------------------------------------------------------------------- audit H3: bounded work

def test_scheduling_thousands_of_overlapping_parts_stays_fast_and_in_order():
    ops = [Op("area", (i % 7 * 30, 0, 0), [(0, 0), (9, 0), (9, 9)], bbox=(0, 0, 100, 100)) for i in range(8000)]
    t0 = time.monotonic()
    out = paint.schedule(ops)
    assert time.monotonic() - t0 < 4
    assert [id(op) for op in out] == [id(op) for op in ops]  # every one overlaps every other: order kept


def test_a_plan_has_a_bounded_number_of_operations_and_points():
    long_thick = Part("line", 0, points=[(i * 0.3, 50 + (i % 2) * 5) for i in range(4000)], line=RED, width=20)
    huge_brush = Part("line", 1, points=[(200 + 150 * __import__("math").cos(i / 500), 200) for i in range(50000)],
                      line=BLUE, width=3)
    many = [Part("rect", 2 + i, box=(i % 300, i % 200, i % 300 + 5, i % 200 + 5), fill=GREEN) for i in range(9000)]
    t0 = time.monotonic()
    ops = paint.plan([long_thick, huge_brush, *many], (0, 0, 400, 400))
    assert time.monotonic() - t0 < 3
    assert len(ops) <= paint.MAX_OPS
    assert len([op for op in ops if op.group == 0]) <= 80  # a thick line: a bounded number of pieces
    assert all(len(op.path) <= paint.MAX_PATH_POINTS for op in ops)
