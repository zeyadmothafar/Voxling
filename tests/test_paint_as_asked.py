"""A drawing in Paint is what was asked, the first time, and "done" rests on the canvas.

27 Dec 2026, "open Paint and draw three circles in different colors": every step had been sent to Paint, the picture was
called done and checked, and the user asked "Why there are lines?". The second drawing asked for a yes and was right.
Stand-ins only: ``FakePaint`` turns the mouse messages into pixels as Paint does; no window, no real Paint, no model."""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from voxling.skills import draw, drawn, end_state
from voxling.skills.base import REGISTRY
from voxling.skills.runner import DraftTracker, SkillRunner
from voxling.win import paint

WHITE = (255, 255, 255)
REQUEST = "Okay, I want you to open Paint and draw three circles in different colors."


def circles(*colours, **more) -> list[dict]:
    return [{"type": "circle", "center": [200 + 300 * i, 500], "radius": 120, "fill": c, **more}
            for i, c in enumerate(colours)]


THREE = circles("red", "blue", "green")
RINGED = circles("red", "blue", "green", outline="black", width=5)  # drawn with the brush as well


class FakePaint:
    """Paint's ribbon (``paint.Controls``) and canvas. ``late``: a brush chosen in its menu takes effect only after the
    next tool was pressed, as on a busy PC. ``jump``: the real pointer moves over the canvas while a brush line is
    drawn, so Paint pulls the line there and back. ``runs``: in the first so many drawings only (None: in all)."""

    def __init__(self, size=(900, 560), *, late=False, jump=None, runs: int | None = 1, readable=True, broken=()):
        self.image = Image.new("RGB", size, WHITE)
        self.late, self.jump, self.runs, self.readable, self.broken = late, jump, runs, readable, set(broken)
        self.setups, self.now, self.waiting = 0, "brush", ""
        self.colours, self.px, self.path, self.moves = {1: (0, 0, 0), 2: WHITE}, 5, [], 0
        self.right, self.closed = False, []

    # the ribbon
    def element(self, name, part=0):
        return name

    def canvas_size(self):
        return self.image.size

    def resize(self, width, height):
        grown = Image.new("RGB", (width, height), self.colours[2] if self.setups else WHITE)
        grown.paste(self.image, (0, 0))
        self.image = grown

    @property
    def _bad(self) -> bool:
        return self.runs is None or self.setups <= self.runs

    def choose(self, button, item, part=0):
        if item == "Select all":
            w, h = self.image.size
            self.closed = [(0, 0), (w, 0), (w, h), (0, h)]
        if button == "Outline":
            self.setups += 1
        if button == "Brushes":
            if self.late and self._bad:
                self.waiting = "brush"
            else:
                self.now = "brush"

    def tool(self, name):
        self.now = name
        if self.waiting:  # the menu's choice arrives after the button that was pressed next
            self.now, self.waiting = self.waiting, ""

    def size(self, px):
        self.px = px

    def colour(self, slot, rgb):
        self.colours[slot] = tuple(rgb)

    # the canvas (a margin of 5 pixels round it, as in Paint)
    def post(self, hwnd, message, wparam, lparam):
        pen = ImageDraw.Draw(self.image)
        at = ((lparam & 0xFFFF) - paint.CANVAS_MARGIN, (lparam >> 16 & 0xFFFF) - paint.CANVAS_MARGIN)
        if message in (paint.WM_LBUTTONDOWN, paint.WM_RBUTTONDOWN):
            self.right, self.path, self.moves = message == paint.WM_RBUTTONDOWN, [at], 0
        elif message == paint.WM_MOUSEMOVE and self.path:
            self.moves += 1
            if self.now == "brush":
                ink = self.colours[2 if self.right else 1]
                if self.jump and self._bad and self.moves == 8:
                    pen.line([self.path[-1], self.jump, self.path[-1]], fill=ink, width=self.px)
                pen.line([self.path[-1], at], fill=ink, width=self.px)
            self.path.append(at)
        elif message in (paint.WM_LBUTTONUP, paint.WM_RBUTTONUP):
            if self.now in ("rect", "oval") and len(self.path) > 1 and self.now not in self.broken:
                (x1, y1), (x2, y2) = self.path[0], at
                box = (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
                ink = self.colours[1 if self.right else 2]
                if self.now == "rect":
                    pen.rectangle((*box[:2], box[2] - 1, box[3] - 1), fill=ink)
                else:
                    pen.ellipse(box, fill=ink)
            self.closed, self.path = self.path, []
        elif message == paint.WM_KEYDOWN and wparam == paint.VK_DELETE and len(self.closed) > 2:
            pen.polygon(self.closed, fill=self.colours[2])
        return True


@pytest.fixture
def in_paint(monkeypatch):
    """``run_live`` on a ``FakePaint``: only Windows is replaced, not the drawing or the look at it."""

    def put(fake: FakePaint) -> FakePaint:
        def shot(win, geo, size):
            return fake.image.copy() if fake.readable else None

        win = paint.PaintWindow(1, 2, 3, 4)
        monkeypatch.setattr(paint, "find_paint", lambda: win)
        monkeypatch.setattr(paint, "Ribbon", lambda w: fake)
        monkeypatch.setattr(paint, "post_message", fake.post)
        monkeypatch.setattr(paint, "_canvas_shot", shot)
        monkeypatch.setattr(paint, "_geometry", lambda ribbon, w, size: paint.Geometry())
        monkeypatch.setattr(paint, "_rect", lambda h, client=False: (0, 0, 922, 582))
        monkeypatch.setattr(paint, "_u", lambda: SimpleNamespace(IsIconic=lambda h: False))
        monkeypatch.setattr(paint, "_com_start", lambda: False)
        monkeypatch.setattr(paint, "_blank", lambda w, geo, size: _one_colour(fake.image))
        monkeypatch.setattr(paint, "fingerprint", lambda w: fake.image.tobytes())
        monkeypatch.setattr(paint, "LOOK_S", 0.0)
        return fake

    return put


def _one_colour(image):
    colours = image.getcolors(maxcolors=2)
    return colours[0][1] if colours and len(colours) == 1 else None


class _Nobody:
    """Nobody touches the mouse or the keyboard."""

    def arm(self):
        pass

    def __call__(self):
        return False


FAST = paint.Pace(move_s=0, area_s=0, run_s=0)


def run_live(fake: FakePaint, shapes, **kw) -> paint.LiveReport:
    def parts(width, height):
        traced = draw.trace(draw.normalize({"shapes": shapes}), (width, height))
        return traced.parts, traced.background

    return paint.run_live(fake.image.size, parts, program="", stop=threading.Event(), pace=FAST, watch=_Nobody(), **kw)


def _at(fake: FakePaint, x: int, y: int):
    """The colour at a place of the 0-1000 grid."""
    return fake.image.getpixel((int(x * fake.image.width / 1000), int(y * fake.image.height / 1000)))


# --------------------------------------------------------------------------- drawing it


@pytest.mark.parametrize("shapes", [THREE, RINGED])
def test_three_circles_come_out_and_the_canvas_proves_it(in_paint, shapes):
    fake = in_paint(FakePaint())
    report = run_live(fake, shapes)
    assert report.ok and report.as_planned is True and not report.redrawn and not report.wrong, report
    assert [_at(fake, x, 500) for x in (200, 500, 800)] == [(255, 0, 0), (0, 0, 255), (0, 128, 0)]
    assert _at(fake, 350, 500) == WHITE


def test_a_brush_that_is_chosen_late_no_longer_draws_the_circles_as_lines(in_paint):
    """The menu's choice arrived after the Oval button: the circle was pulled open with the brush, corner to corner."""
    fake = in_paint(FakePaint(late=True, runs=None))
    report = run_live(fake, RINGED)
    assert report.as_planned is True and not report.redrawn, report.wrong
    assert _at(fake, 200, 500) == (255, 0, 0)


@pytest.mark.parametrize("jump", [(880, 20), (450, 550)])
def test_stray_lines_are_seen_and_the_picture_is_drawn_again(in_paint, jump):
    fake = in_paint(FakePaint(jump=jump))
    report = run_live(fake, RINGED)
    assert report.ok and report.redrawn and report.as_planned is True, report
    clean = in_paint(FakePaint())
    run_live(clean, RINGED)
    assert fake.image.tobytes() == clean.image.tobytes()  # nothing of the first try is left


def test_lines_that_stay_are_never_called_done(in_paint):
    fake = in_paint(FakePaint(jump=(880, 20), runs=None))
    report = run_live(fake, RINGED)
    assert report.ok and report.redrawn and report.as_planned is False and "marks" in report.wrong
    assert fake.setups == 2, "drawn again once, not for ever"


def test_circles_that_never_come_are_noticed(in_paint):
    report = run_live(in_paint(FakePaint(broken={"oval"})), THREE)
    assert report.as_planned is False and "3 of the 3 shapes are not there" in report.wrong


def test_a_canvas_that_cannot_be_read_proves_nothing(in_paint):
    fake = in_paint(FakePaint(readable=False))
    report = run_live(fake, THREE)
    assert report.ok and report.as_planned is None and not report.redrawn


def test_the_users_own_picture_round_the_drawing_is_kept(in_paint):
    fake = FakePaint((1100, 500), jump=(500, 30))
    ImageDraw.Draw(fake.image).rectangle((0, 0, 60, 499), fill=(90, 60, 30))
    in_paint(fake)

    def parts(width, height):
        traced = draw.trace(draw.normalize({"shapes": RINGED}), (width, height))
        return traced.parts, traced.background

    report = paint.run_live((900, 560), parts, program="", stop=threading.Event(), pace=FAST, watch=_Nobody())
    assert report.area[0] > 60 and report.redrawn and report.as_planned is True, report
    assert fake.image.getpixel((30, 250)) == (90, 60, 30)


def test_a_street_drawn_as_planned_passes_the_look(in_paint):
    """Many objects, thin lines, text and see-through colours: how an edge runs is no reason to draw it again."""
    street = [{"type": "sky"}, {"type": "sun", "box": [840, 40, 960, 190]}, {"type": "ground", "box": [0, 520, 1000, 1000]},
              {"type": "tree", "box": [20, 300, 160, 560]}, {"type": "road", "box": [0, 540, 1000, 900], "sidewalks": True},
              {"type": "house", "box": [200, 200, 420, 540]}, {"type": "person", "box": [460, 420, 520, 560]},
              {"type": "sign", "box": [600, 250, 800, 530], "text": "BAKERY"},
              *({"type": "car", "box": [40 + 320 * i, 600, 260 + 320 * i, 720], "color": c}
                for i, c in enumerate(("blue", "red", "yellow")))]
    fake = in_paint(FakePaint())
    began = time.perf_counter()
    report = run_live(fake, street)
    assert report.ok and report.as_planned is True and not report.redrawn, report.wrong
    assert time.perf_counter() - began < 60


@pytest.mark.parametrize("zoom", [0.5, 0.75, 2.0])
def test_a_zoomed_canvas_is_judged_as_it_shows(zoom):
    ops = paint.plan(draw.trace(draw.normalize({"shapes": RINGED}), (900, 560)).parts, (0, 0, 900, 560))
    shown, _owner = paint.expected(ops, (900, 560), WHITE)
    shot = shown.resize((int(900 * zoom), int(560 * zoom)), Image.Resampling.BILINEAR)
    whole = (900, 560), (0, 0, 900, 560), WHITE, zoom
    assert paint.compare(shot, ops, *whole) == ""
    ImageDraw.Draw(shot).line((0, 0, shot.width, shot.height), fill=(0, 0, 0), width=4)
    assert "marks" in paint.compare(shot, ops, *whole)


# --------------------------------------------------------------------------- what was asked


@pytest.mark.parametrize("words, counts", [
    (REQUEST, {"circle": 3}), ("Dibuja tres círculos grandes de colores diferentes en Paint", {"circle": 3}),
    ("Dessine trois cercles de différentes couleurs", {"circle": 3}),
    ("Teken drie cirkels in verschillende kleuren", {"circle": 3}), ("ارسم ثلاث دوائر بألوان مختلفة", {"circle": 3}),
    ("ارسم دائرتين بألوان مختلفة", {"circle": 2})])
def test_the_request_is_read_in_five_languages(words, counts):
    wish = drawn.wish(words)
    assert wish.counts == counts and wish.different and wish.apart


def test_what_the_words_leave_open_stays_open():
    assert not drawn.wish("Open Paint and draw a house with a car")
    assert not drawn.wish("draw a circle")
    assert not drawn.wish("Draw three big overlapping circles").apart
    assert drawn.wish("two red squares and four yellow stars").counts == {"square": 2, "star": 4}
    assert drawn.wish("three circles: a red one, a blue one and a black one").colours == ["red", "blue", "black"]
    assert drawn.wish("three circles, but no red").colours == []


@pytest.mark.parametrize("shapes, wrong", [
    (THREE, ""), (RINGED, ""),
    (circles("red", "blue"), "3 circles were asked for and the picture has 2"),
    (circles("red", "blue", "white"), "the picture has 2"),  # white on white: nobody sees it
    (circles("red", "red", "blue"), "only 2 differ"),
    (circles("red", "red", "#FF1010"), "only 1 differs"),
    ([{**c, "center": [400 + 60 * i, 500]} for i, c in enumerate(THREE)], "circle 1 and circle 2 lie on top of each other"),
    (circles(None, None, None, outline="black"), "only 1 differs"),
    ([{"type": "circle", "center": [200 + 300 * i, 500], "radius": 120, "outline": c} for i, c in
      enumerate(("red", "blue", "green"))], "")])
def test_numbers_colours_and_places_are_compared(shapes, wrong):
    found = drawn.problems({"shapes": shapes}, drawn.wish(REQUEST))
    assert (not found) if not wrong else (len(found) == 1 and wrong in found[0]), found


def test_named_colours_and_pictures_of_objects():
    asked = drawn.wish("draw three circles, a red circle, a blue circle and a black circle")
    assert not drawn.problems({"shapes": circles("crimson", "#1E90FF", "black")}, asked)
    assert drawn.problems({"shapes": circles("red", "blue", "green")}, asked) == ["nothing in it is black"]
    cars = {"shapes": [{"type": "car", "box": [100, 300, 900, 800]}]}
    assert not drawn.problems(cars, drawn.wish("draw a car with two circles for its lights"))
    assert drawn.shown({"shapes": THREE}) == "3 circles (red, blue, green), clear of each other"
    assert drawn.shown(cars) == ""


# --------------------------------------------------------------------------- the skill


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "data"))
    for name in ("Desktop", "Documents", "Downloads", "Pictures"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(draw, "_LEFT", None)
    monkeypatch.setattr(draw, "_SENT_BACK", "")
    return tmp_path


@pytest.fixture
def live_route(monkeypatch):
    """The skill's live route, on the ``FakePaint`` in place."""

    def route(args, picture, stop):
        new = args.get("new_canvas")
        return paint.run_live(picture, lambda w, h: (lambda t: (t.parts, t.background))(draw.trace(args, (w, h))), program="",
                              stop=stop, pace=FAST, watch=_Nobody(), new_picture=None if new is None else bool(new))

    monkeypatch.setattr(draw, "_live_route", route)


def _runner(home: Path, request: str = REQUEST) -> SkillRunner:
    settings = SimpleNamespace(save_ask=True, save_folder="", confirmations=True, provider="gemini:chat")
    r = SkillRunner(settings, home=home, registry=REGISTRY)
    r.drafts = DraftTracker(request)
    return r


def _draw(r: SkillRunner, shapes, *, answer=False, **more) -> tuple[dict, list]:
    asked = []

    async def confirm(request):
        asked.append(request)
        return answer

    return asyncio.run(r.call("draw.picture", {"shapes": shapes, **more}, mode="background", confirm=confirm)), asked


def _end(r: SkillRunner, *steps, request=REQUEST) -> end_state.EndState:
    return asyncio.run(r.final_look([end_state.Step("draw.picture", {"shapes": s}, out) for s, out in steps], request=request))


def test_the_first_drawing_is_right_and_the_end_tells_what_is_on_the_canvas(home, in_paint, live_route):
    fake = in_paint(FakePaint(late=True, jump=(880, 20)))  # both faults of a busy PC at once
    r = _runner(home)
    out, asked = _draw(r, RINGED)
    assert out["ok"] and out["verified"] is True and not asked, out
    assert "shows the picture as planned" in out["seen"]
    assert [_at(fake, x, 500) for x in (200, 500, 800)] == [(255, 0, 0), (0, 0, 255), (0, 128, 0)]
    end = _end(r, (RINGED, out))
    assert end.complete and end.matched
    assert end.there == ["a picture in Paint: 3 circles (red, blue, green), clear of each other; Paint's canvas was looked at "
                         "and shows just that"]


def test_a_drawing_with_lines_across_it_is_not_done(home, in_paint, live_route):
    """The fault itself: all steps sent, lines on the canvas."""
    in_paint(FakePaint(jump=(880, 20), runs=None))
    r = _runner(home)
    out, _asked = _draw(r, RINGED)
    assert out.get("verified") is None and "unconfirmed" in out["data"]
    assert "did not come out right" in out["summary"] and "never say it is done" in out["summary"]
    end = _end(r, (RINGED, out))
    assert end.doubts and not end.there


def test_a_picture_that_is_not_as_asked_is_sent_back_before_it_is_drawn(home, in_paint, live_route):
    fake = in_paint(FakePaint())
    r = _runner(home)
    out, _asked = _draw(r, circles("red", "blue"))
    assert not out["ok"] and "3 circles were asked for and the picture has 2" in out["summary"]
    assert not fake.setups, "nothing was drawn"
    out, _asked = _draw(r, THREE)
    assert out["ok"] and out["verified"] is True


def test_it_is_sent_back_once_and_then_the_end_says_what_is_missing(home, in_paint, live_route):
    in_paint(FakePaint())
    r = _runner(home)
    two = circles("red", "blue")
    assert not _draw(r, two)[0]["ok"]
    out, _asked = _draw(r, two)
    assert out["ok"], "words read wrongly never block a drawing"
    end = _end(r, (two, out))
    assert not end.complete and end.missing == ["in the picture, 3 circles were asked for and the picture has 2"]


def test_the_same_picture_again_needs_no_question_while_only_voxlings_is_there(home, in_paint, live_route):
    fake = in_paint(FakePaint())
    r = _runner(home)
    _draw(r, THREE)
    out, asked = _draw(r, circles("red", "blue", "orange"), new_canvas=True)
    assert out["ok"] and not asked and _at(fake, 800, 500) == (255, 165, 0)
    # another picture is not "try again": the one that is there may be wanted
    out, asked = _draw(r, [{"type": "house", "box": [200, 200, 800, 900]}], new_canvas=True)
    assert len(asked) == 1 and not out["ok"]
    # one dot of the user's own, and it asks again
    fake.image.putpixel((450, 20), (0, 0, 0))
    out, asked = _draw(r, THREE, new_canvas=True)
    assert len(asked) == 1 and asked[0]["kind"] == "delete" and not out["ok"]


# --------------------------------------------------------------------------- no call to a skill that does not exist


def _voice(named, args) -> tuple[dict, list]:
    """The voice calls the skill tool with ``named``: what it hears back, and the skills that ran."""
    from tests import test_live_session as live
    from tests import test_verified_completion as contract
    from voxling.skills.base import SkillResult

    ran: list = []
    done = SkillResult(True, "Drew it.", verified=True, seen="there")

    async def main():
        skills = contract._registry(contract._skill("draw.picture", done, ran), contract._skill("files.open", done, ran))
        h, _judge = contract._live(skills=skills)
        await h.session.start()
        await live.say_line(h, REQUEST)
        h.backend.push(live.LiveEvent("tool_call", call_id="s1", name="skill", args={"name": named, "args": args}))
        await live.until(lambda: h.backend.result("s1") is not None)
        out = h.backend.result("s1")
        await h.session.stop()
        return out

    return live.run(main()), ran


@pytest.mark.parametrize("named", ["draw_picture", "default_api:draw.picture", "draw.picture"])
def test_a_name_that_means_a_skill_runs_that_skill(named):
    out, ran = _voice(named, {})
    assert out["ok"] and out["skill"] == "draw.picture" and ran == ["draw.picture"], out


def test_a_name_that_means_none_never_reaches_the_skills():
    out, ran = _voice("paint.clear_picture", "{}")
    assert not ran and not out["ok"] and out["status"] == "unknown"
    assert "Nothing was done" in out["error"] and "draw.picture" in out["error"] and "files.open" not in out["error"]
