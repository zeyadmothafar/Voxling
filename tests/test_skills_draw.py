"""draw.picture: shapes rendered to a PNG in temporary user folders; Paint is never really started or
driven (the live route is faked: see ``live``)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from voxling.skills import apps, draw
from voxling.skills.base import GROUPS, REGISTRY, load_all
from voxling.skills.runner import SkillRunner, catalogue
from voxling.win import paint as live_paint

RED, BLUE, GREEN, YELLOW, PURPLE = (255, 0, 0), (0, 0, 255), (0, 128, 0), (255, 255, 0), (128, 0, 128)
WHITE, BLACK, ORANGE, GOLD = (255, 255, 255), (0, 0, 0), (255, 165, 0), (255, 215, 0)
REAL_LAUNCH = draw._launch_paint  # before any test replaces it


@pytest.fixture(autouse=True)
def paint(monkeypatch):
    """Every test: opening in Paint is recorded, never done."""
    opened: list[Path] = []

    def fake(path):
        opened.append(Path(path))
        return True

    monkeypatch.setattr(draw, "_launch_paint", fake)
    return opened


@pytest.fixture(autouse=True)
def live(monkeypatch):
    """Every test: drawing live in Paint is recorded, never done. By default it reports that there is
    no classic Paint (so the picture is opened instead); a test sets ``live.report`` to change that."""
    state = SimpleNamespace(calls=[], report=live_paint.LiveReport(ok=False, reason="no classic Paint here"))

    def fake(args, picture, stop):
        state.calls.append((args, picture, stop))
        return state.report

    monkeypatch.setattr(draw, "_live_route", fake)
    return state


def runner(home: Path) -> SkillRunner:
    for name in ("Desktop", "Documents", "Pictures"):
        (home / name).mkdir(exist_ok=True)
    return SkillRunner(SimpleNamespace(provider="gemini:chat", confirmations=True), home=home, registry=REGISTRY)


def call(r: SkillRunner, args: dict, mode: str = "background") -> dict:
    async def approve(_request):
        return True

    return asyncio.run(r.call("draw.picture", args, mode=mode, confirm=approve))


def near(actual, expected, tol: int = 10) -> bool:
    return all(abs(a - e) <= tol for a, e in zip(actual[:3], expected))


def count(img: Image.Image, test) -> int:
    return sum(n for n, colour in img.getcolors(img.width * img.height) if test(colour))


def picture(result: dict) -> Image.Image:
    assert result["ok"], result
    with Image.open(result["data"]["path"]) as img:
        return img.convert("RGB")


def test_every_shape_type_renders_where_it_was_put(tmp_path, paint):
    shapes = [
        {"type": "rect", "box": [50, 50, 150, 150], "fill": "red"},
        {"type": "rounded_rect", "box": [200, 50, 300, 150], "fill": "blue", "radius": 30},
        {"type": "ellipse", "box": [350, 50, 450, 150], "fill": "green"},
        {"type": "circle", "center": [550, 100], "radius": 50, "fill": "yellow"},
        {"type": "polygon", "points": [[650, 150], [700, 50], [750, 150]], "fill": "purple"},
        {"type": "line", "points": [[50, 250], [450, 250]], "outline": "black", "width": 10},
        {"type": "polyline", "points": [[50, 300], [250, 400], [450, 300]], "outline": "orange", "width": 10},
        {"type": "arc", "box": [500, 200, 700, 400], "start": 0, "end": 180, "outline": "blue", "width": 10},
        {"type": "star", "center": [850, 300], "radius": 80, "fill": "gold"},
        {"type": "text", "text": "HELLO", "center": [500, 700], "size": 80, "fill": "black"},
    ]
    result = call(runner(tmp_path), {"shapes": shapes, "width": 1000, "height": 1000, "open_in": "none"})
    img = picture(result)
    assert img.size == (1000, 1000)
    assert result["data"]["shapes_drawn"] == 10 and result["data"]["skipped"] == []
    assert result["data"]["opened"] is False and not paint
    px = img.getpixel
    assert near(px((100, 100)), RED) and near(px((40, 40)), WHITE)
    assert near(px((250, 100)), BLUE) and near(px((202, 52)), WHITE)  # its corners are rounded
    assert near(px((400, 100)), GREEN) and near(px((353, 53)), WHITE)
    assert near(px((550, 100)), YELLOW) and near(px((550, 145)), YELLOW) and near(px((510, 62)), WHITE)
    assert near(px((700, 130)), PURPLE) and near(px((655, 60)), WHITE)
    assert near(px((250, 250)), BLACK) and near(px((250, 262)), WHITE)
    assert near(px((150, 350)), ORANGE) and near(px((250, 350)), WHITE)
    assert near(px((600, 396)), BLUE) and near(px((600, 205)), WHITE)  # 0-180 degrees: the lower half
    assert near(px((850, 300)), GOLD) and near(px((850, 232)), GOLD)  # the top spike
    inner = (850 + 70 * 0.588, 300 - 70 * 0.809)  # between two spikes, past the inner radius
    assert near(px(tuple(round(v) for v in inner)), WHITE)
    text = img.crop((300, 620, 700, 780))
    dark = count(text, lambda p: sum(p) < 200)
    assert dark > 1000 and near(px((500, 850)), WHITE)


def test_text_fits_its_box_and_arabic_is_joined_right_to_left(tmp_path):
    shaped, rtl = draw.display_text("سلام")
    assert rtl
    if not draw.features.check("raqm"):
        # joined letter forms, in display (right-to-left) order
        assert shaped == "\uFEE1\uFEFC\uFEB3"
    long = {"type": "text", "text": "A very long title that must shrink", "box": [100, 100, 400, 200], "size": 200}
    arabic = {"type": "text", "text": "سيارة حمراء 2", "box": [500, 100, 900, 200], "color": "dark red"}
    img = picture(call(runner(tmp_path), {"shapes": [long, arabic], "width": 1000, "height": 1000,
                                          "open_in": "none"}))
    # nothing drawn outside either box, something drawn inside each
    assert all(near(img.getpixel((x, 150)), WHITE) for x in (80, 420, 480, 920))
    for box in ((100, 100, 400, 200), (500, 100, 900, 200)):
        assert count(img.crop(box), lambda p: p != WHITE) > 300


def test_the_grid_covers_a_wide_canvas_and_circles_stay_round(tmp_path):
    shapes = [{"type": "rect", "box": [500, 500, 600, 600], "fill": "red"},
              {"type": "circle", "center": [250, 500], "radius": 100, "fill": "blue"},
              {"type": "rect", "box": [0, 0, 1000, 1000], "outline": "black", "width": 2, "fill": "none", "z": -1}]
    result = call(runner(tmp_path), {"shapes": shapes, "width": 1600, "height": 800, "open_in": "none"})
    img = picture(result)
    assert img.size == (1600, 800) and (result["data"]["width"], result["data"]["height"]) == (1600, 800)
    px = img.getpixel
    # x by 1.6, y by 0.8: the box is 800-960 by 400-480
    assert near(px((880, 440)), RED) and near(px((805, 405)), RED) and near(px((955, 475)), RED)
    assert near(px((790, 440)), WHITE) and near(px((970, 440)), WHITE) and near(px((880, 390)), WHITE)
    # radius 100 is 80 px (the shorter side): the same each way around (400, 400)
    for dx, dy in ((75, 0), (-75, 0), (0, 75), (0, -75)):
        assert near(px((400 + dx, 400 + dy)), BLUE)
    for dx, dy in ((86, 0), (-86, 0), (0, 86), (0, -86)):
        assert near(px((400 + dx, 400 + dy)), WHITE)
    assert near(px((0, 400)), BLACK) and near(px((1599, 400)), BLACK)  # the frame is under the shapes


def test_default_size_and_background(tmp_path):
    result = call(runner(tmp_path), {"shapes": [{"type": "circle", "center": [500, 500], "radius": 10}],
                                     "background": "sky blue", "open_in": "none"})
    img = picture(result)
    assert img.size == draw.DEFAULT_SIZE
    assert near(img.getpixel((5, 5)), (135, 206, 235))
    assert near(img.getpixel((800, 500)), (135, 206, 235))  # no fill given: only a black outline


def test_near_miss_arguments_are_normalised():
    args = draw.normalize({
        "elements": [
            {"kind": "rectangle", "color": [255, 0, 0], "x": 10, "y": 20, "width": 100, "height": 50},
            {"shape": "oval", "colour": "sky blue", "bbox": [[1, 2], [3, 4]], "z_index": 2},
            {"type": "Line", "points": [0, 0, 100, 100], "color": "dark gray", "thickness": 5},
            {"type": "rounded rectangle", "box": {"x": 1, "y": 2, "w": 3, "h": 4}, "fill": [0.0, 0.5, 1.0]},
            {"type": "star", "centre": {"x": 5, "y": 6}, "r": 7, "points": 6},
            {"text": "Hi", "position": [1, 2], "font_size": 30, "color": "white"},
            {"type": "triangle", "box": [0, 0, 100, 100], "fill": "red"},
            {"type": "line", "start": [1, 2], "end": [3, 4]},
            {"type": "line", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "colour": "blue"},
        ],
        "size": "800x600", "bg": "black", "open": "no", "name": "My car.png",
    })
    rect, oval, line, rounded, star, text, triangle, line2, line3 = args["shapes"]
    assert rect == {"type": "rect", "fill": "#ff0000", "box": [10, 20, 110, 70]}
    assert oval["type"] == "ellipse" and oval["fill"] == "sky blue" and oval["box"] == [1, 2, 3, 4] and oval["z"] == 2
    assert line == {"type": "line", "points": [[0, 0], [100, 100]], "outline": "dark gray", "width": 5}
    assert rounded["type"] == "rounded_rect" and rounded["box"] == [1, 2, 4, 6] and rounded["fill"] == "#0080ff"
    assert star["type"] == "star" and star["center"] == [5, 6] and star["radius"] == 7 and star["spikes"] == 6
    assert text == {"type": "text", "text": "Hi", "center": [1, 2], "size": 30, "fill": "white"}
    assert triangle["type"] == "polygon" and triangle["points"] == [[50, 0], [100, 100], [0, 100]]
    assert line2["points"] == [[1, 2], [3, 4]] and line3["points"] == [[1, 2], [3, 4]]
    assert line3["outline"] == "blue"
    assert (args["width"], args["height"], args["background"], args["open_in"]) == (800, 600, "black", "none")
    assert args["title"] == "My car" and "elements" not in args
    assert draw.normalize(args) == args  # a second pass changes nothing


def test_colour_names_and_values():
    assert draw.parse_colour("red") == RED
    assert draw.parse_colour("dark gray") == (169, 169, 169)
    assert draw.parse_colour("Sky Blue") == (135, 206, 235)
    assert draw.parse_colour("#00ff00") == (0, 255, 0) and draw.parse_colour("00f") == BLUE
    assert draw.parse_colour([0, 0, 255]) == BLUE and draw.parse_colour("rgb(1, 2, 3)") == (1, 2, 3)
    assert draw.parse_colour("navy blue") == (0, 0, 128)
    assert draw.parse_colour("dark yellow") == (153, 153, 0)
    assert draw.parse_colour("blurple") is None and draw.parse_colour(42) is None


def test_near_misses_through_the_skill_runner(tmp_path):
    r = runner(tmp_path)
    fractions = call(r, {"objects": [{"shape": "rectangle", "colour": "red", "bbox": [0.1, 0.1, 0.3, 0.3]}],
                         "size": [1000, 1000], "open": False})
    img = picture(fractions)
    assert near(img.getpixel((200, 200)), RED) and near(img.getpixel((350, 350)), WHITE)
    # pixel coordinates of the canvas itself are mapped back exactly
    pixels = call(r, {"shapes": [{"type": "rect", "box": [1500, 500, 1900, 900], "fill": "red"}],
                      "width": 2000, "height": 1000, "open_in": "none"})
    img = picture(pixels)
    assert near(img.getpixel((1700, 700)), RED) and near(img.getpixel((1450, 700)), WHITE)
    assert any("pixels" in w for w in pixels["data"]["warnings"])
    # anything larger is scaled down to fit, keeping its proportions
    big = call(r, {"shapes": [{"type": "rect", "box": [2500, 2500, 5000, 5000], "fill": "red"}],
                   "width": 1000, "height": 1000, "open_in": "none"})
    img = picture(big)
    assert near(img.getpixel((750, 750)), RED) and near(img.getpixel((450, 450)), WHITE)


def test_bad_shapes_and_colours_are_skipped_and_reported(tmp_path):
    shapes = [{"type": "hexagon", "box": [0, 0, 10, 10]},
              {"type": "rect"},
              {"type": "rect", "box": [100, 100, 300, 300], "fill": "blurple"},
              {"type": "polygon", "points": [[1, 1], [2, 2]]},
              {"type": "line", "points": [[400, 400], [600, 400]], "color": "not-a-colour", "width": 8},
              {"type": "text", "center": [500, 500]}]
    result = call(runner(tmp_path), {"shapes": shapes, "width": 1000, "height": 1000, "open_in": "none"})
    # Fewer shapes drawn than asked for: the read-back says so, and the runner reports the call as not done
    # (the completion contract), while the picture of what could be drawn is still saved.
    assert not result["ok"] and result["verified"] is False and result["seen"].startswith("drew 2 of 6 shapes")
    img = picture({**result, "ok": True})
    data = result["data"]
    assert data["shapes_drawn"] == 2
    assert [s["index"] for s in data["skipped"]] == [0, 1, 3, 5]
    assert "unknown type 'hexagon'" in data["skipped"][0]["reason"] and "box" in data["skipped"][1]["reason"]
    assert "points" in data["skipped"][2]["reason"] and "text" in data["skipped"][3]["reason"]
    assert any("blurple" in w for w in data["warnings"]) and any("not-a-colour" in w for w in data["warnings"])
    assert "4 shapes were skipped" in result["summary"]
    assert near(img.getpixel((200, 200)), (128, 128, 128)) and near(img.getpixel((500, 400)), BLACK)


def test_nothing_drawable_saves_nothing_and_explains_the_format(tmp_path, paint):
    result = call(runner(tmp_path), {"shapes": [{"type": "blob"}, {"type": "circle"}]})
    assert not result["ok"] and result["data"]["shapes_drawn"] == 0 and len(result["data"]["skipped"]) == 2
    assert '"type": rect|' in result["summary"] and result["error"] == "Voxling could not do that as it was asked."
    assert not (tmp_path / "Pictures" / "Voxling").exists() and not paint


def test_files_are_new_pngs_in_pictures_voxling_named_by_title(tmp_path):
    r = runner(tmp_path)
    args = {"shapes": [{"type": "rect", "box": [0, 0, 500, 500], "fill": "red"}], "title": "Red car: v1",
            "open_in": "none"}
    first, second = call(r, args), call(r, args)
    folder = tmp_path / "Pictures" / "Voxling"
    assert Path(first["data"]["path"]) == folder / "Red car v1.png"
    assert Path(second["data"]["path"]) == folder / "Red car v1 2.png"
    untitled = call(r, {"shapes": args["shapes"], "open_in": "none"})
    assert Path(untitled["data"]["path"]).parent == folder and Path(untitled["data"]["path"]).name.startswith("Drawing ")
    into_folder = call(r, {**args, "path": "Desktop"})
    assert Path(into_folder["data"]["path"]) == tmp_path / "Desktop" / "Red car v1.png"
    named = call(r, {**args, "path": "Documents\\car.png"})
    assert Path(named["data"]["path"]) == tmp_path / "Documents" / "car.png"
    assert Image.open(named["data"]["path"]).format == "PNG"


def test_unsafe_or_taken_destinations_are_refused(tmp_path, paint):
    r = runner(tmp_path)
    shapes = [{"type": "rect", "box": [0, 0, 500, 500], "fill": "red"}]
    existing = tmp_path / "Desktop" / "car.png"
    existing.write_bytes(b"keep me")
    taken = call(r, {"shapes": shapes, "path": str(existing)})
    assert not taken["ok"] and "already exists" in taken["summary"] and existing.read_bytes() == b"keep me"
    (tmp_path / ".ssh").mkdir()
    for bad in (str(tmp_path / ".ssh" / "car.png"), "\\\\.\\C:\\car.png", "\\\\server\\share\\car.png",
                "Desktop\\car.jpg", "Desktop\\NUL.png", "Desktop\\missing\\car.png"):
        result = call(r, {"shapes": shapes, "path": bad})
        assert not result["ok"], bad
    assert not paint and not (tmp_path / ".ssh" / "car.png").exists()
    assert not (tmp_path / "Pictures" / "Voxling").exists()


def test_practice_mode_writes_nothing(tmp_path, paint):
    result = call(runner(tmp_path), {"shapes": [{"type": "rect", "box": [0, 0, 5, 5]}]}, mode="dry-run")
    assert result["status"] == "practice" and "Paint" in result["summary"]
    assert not (tmp_path / "Pictures" / "Voxling").exists() and not paint


def test_the_picture_opens_in_paint_unless_told_not_to(tmp_path, paint, live):
    r = runner(tmp_path)
    shapes = [{"type": "circle", "center": [500, 500], "radius": 100, "fill": "red"}]
    shown = call(r, {"shapes": shapes, "open_in": "paint"})
    assert not live.calls
    assert shown["data"]["opened"] is True and paint == [Path(shown["data"]["path"])]
    assert "opened it in Paint" in shown["summary"]
    hidden = call(r, {"shapes": shapes, "open_in": "none"})
    assert hidden["ok"] and hidden["data"]["opened"] is False and len(paint) == 1


def test_paint_is_started_with_the_file_through_the_apps_launcher(tmp_path, monkeypatch, paint):
    calls = []

    class Backend:
        def open_with(self, kind, value, file_path):
            calls.append((kind, value, file_path))
            if "fail" in file_path:
                raise OSError("no")

    program = r"C:\Windows\System32\mspaint.exe"
    monkeypatch.setattr(draw, "_paint_program", lambda: program)
    previous = apps.set_backend(Backend())
    try:
        target = tmp_path / "My car (1).png"
        assert REAL_LAUNCH(target) is True
        assert calls == [("exe", program, str(target))]
        assert REAL_LAUNCH(tmp_path / "fail.png") is False
        monkeypatch.setattr(draw, "_paint_program", lambda: "")
        assert REAL_LAUNCH(target) is False and len(calls) == 2
    finally:
        apps.set_backend(previous)


def test_paint_that_will_not_start_still_keeps_the_picture(tmp_path, monkeypatch):
    monkeypatch.setattr(draw, "_launch_paint", lambda path: False)
    result = call(runner(tmp_path), {"shapes": [{"type": "rect", "box": [0, 0, 5, 5], "fill": "red"}],
                                     "open_in": "paint"})
    assert result["ok"] and result["data"]["opened"] is False and Path(result["data"]["path"]).is_file()
    assert "could not be opened" in result["summary"]


def test_registered_in_its_own_group_and_listed_in_the_catalogue():
    skills = load_all()
    assert "draw.picture" in skills and "draw" in GROUPS
    listing = catalogue(skills)
    assert "[draw]" in listing and "draw.picture(shapes" in listing


# --------------------------------------------------------------------------- ready-made objects

from PIL import ImageChops, ImageOps  # noqa: E402

from voxling.skills import clipboard  # noqa: E402


class FakeClipboard(clipboard.WindowsClipboard):
    """The real ``set_image`` (it builds the DIB), with the Win32 calls recorded instead of made."""

    def __init__(self, fail: bool = False):
        self.put: list[tuple[int, bytes]] = []
        self.fail = fail
        self._u = SimpleNamespace(EmptyClipboard=lambda: True, CloseClipboard=lambda: True,
                                  RegisterClipboardFormatW=lambda name: 0xC0DE)

    def _open(self):
        if self.fail:
            raise draw.Refused("Another app is using the clipboard; try again in a moment.")

    def _put(self, fmt_id, data):
        self.put.append((fmt_id, bytes(data)))


@pytest.fixture(autouse=True)
def fake_clipboard(monkeypatch):
    """Every test: the Windows clipboard is never touched."""
    board = FakeClipboard()
    monkeypatch.setattr(clipboard, "CLIPBOARD", lambda: board)
    return board


def drawn_bbox(img: Image.Image, background=WHITE):
    return ImageChops.difference(img, Image.new("RGB", img.size, background)).getbbox()


def render_one(shape: dict, size=(1000, 1000)) -> Image.Image:
    img, drawn, skipped, warnings = draw.render(draw.normalize({"shapes": [shape], "width": size[0],
                                                                "height": size[1]}))
    assert drawn == 1 and skipped == [] and warnings == [], (shape, skipped, warnings)
    return img


@pytest.mark.parametrize("kind", draw.OBJECT_TYPES)
def test_every_object_draws_inside_its_box(kind):
    for box in ([300, 300, 700, 700], [100, 420, 900, 580], [440, 100, 560, 900]):
        img = render_one({"type": kind, "box": box})
        bbox = drawn_bbox(img)
        assert bbox is not None, (kind, box)
        x1, y1, x2, y2 = bbox
        margin = 2
        assert x1 >= box[0] - margin and y1 >= box[1] - margin, (kind, box, bbox)
        assert x2 <= box[2] + margin and y2 <= box[3] + margin, (kind, box, bbox)
        inside = img.crop(tuple(box))
        area = (box[2] - box[0]) * (box[3] - box[1])
        assert count(inside, lambda p: p != WHITE) > min(area * 0.04, 1000), (kind, box)
        if not draw._OBJECTS[kind].stretch:  # centred, and standing on the bottom of its box
            assert abs((x1 + x2) / 2 - (box[0] + box[2]) / 2) <= max(12, (box[2] - box[0]) * 0.2), (kind, box)
            if kind not in ("airplane", "cloud", "sun", "moon", "fish", "heart"):  # these float
                assert y2 >= box[3] - 12, (kind, box, bbox)


def test_objects_keep_their_proportions_and_stretchy_ones_fill_the_box():
    wide = drawn_bbox(render_one({"type": "car", "box": [0, 0, 1000, 1000]}))
    tall = drawn_bbox(render_one({"type": "car", "box": [400, 0, 600, 1000]}))
    for x1, y1, x2, y2 in (wide, tall):
        assert 2.0 < (x2 - x1) / (y2 - y1) < 2.8  # a car stays a car shape
    assert tall[3] >= 990 and tall[1] > 900  # on the bottom of its tall box
    road = drawn_bbox(render_one({"type": "road", "box": [0, 600, 1000, 800]}))
    assert all(abs(a - b) <= 1 for a, b in zip(road, (0, 600, 1000, 800)))
    sky = drawn_bbox(render_one({"type": "sky"}))  # no box: the whole picture
    assert sky == (0, 0, 1000, 1000)


@pytest.mark.parametrize("kind", ["car", "truck", "bus", "person", "dog", "bird", "fish", "street_lamp", "arrow"])
def test_facing_left_mirrors_the_object(kind):
    box = [200, 300, 800, 700]
    right = render_one({"type": kind, "box": box})
    left = render_one({"type": kind, "box": box, "facing": "left"})

    def diff(a, b):
        return sum(ImageChops.difference(a, b).convert("L").histogram()[i] * i for i in range(256)) / (
            a.width * a.height)

    mirrored = diff(ImageOps.mirror(right), left)
    assert mirrored < 0.6 and diff(right, left) > max(0.15, 3 * mirrored)


def test_arrow_points_up_and_down():
    up = render_one({"type": "arrow", "box": [400, 100, 600, 900], "facing": "up"})
    down = render_one({"type": "arrow", "box": [400, 100, 600, 900], "facing": "down"})
    blue = draw._OBJECTS["arrow"].main
    # the head is the wide end
    assert near(up.getpixel((430, 190)), blue) and near(up.getpixel((430, 810)), WHITE)
    assert near(down.getpixel((430, 810)), blue) and near(down.getpixel((430, 190)), WHITE)


def test_object_colours_apply():
    def has(img, colour, n=2000):
        return count(img, lambda p: near(p, colour, 3)) >= n

    car = render_one({"type": "car", "box": [100, 300, 900, 700], "color": "#2266dd"})
    assert has(car, (0x22, 0x66, 0xDD)) and not has(car, draw._OBJECTS["car"].main, 50)
    flat = render_one({"type": "car", "box": [100, 300, 900, 700], "color": "red"})
    assert has(flat, draw._FLAT["red"]) and not has(flat, RED, 50)  # a plain word: the softer red
    black_wheels = render_one({"type": "car", "box": [100, 300, 900, 700], "wheels": "black"})
    assert has(black_wheels, draw._FLAT["black"], 500)
    house = render_one({"type": "house", "box": [200, 200, 800, 800], "fill": "#eeeeaa", "roof": "#22aa22"})
    assert has(house, (0xEE, 0xEE, 0xAA)) and has(house, (0x22, 0xAA, 0x22))
    person = render_one({"type": "person", "box": [300, 100, 700, 900], "shirt": "#cc3333", "trousers": "#3333cc"})
    assert has(person, (0xCC, 0x33, 0x33), 1000) and has(person, (0x33, 0x33, 0xCC), 1000)
    light = render_one({"type": "traffic light", "box": [400, 100, 600, 900], "color": "green"})
    assert has(light, draw._LIGHTS["green"], 300) and not has(light, draw._LIGHTS["red"], 50)
    plain = render_one({"type": "cloud", "box": [100, 100, 900, 900], "outline": "none"})
    assert not has(plain, draw._mix((255, 255, 255), (120, 150, 190), 0.45), 20)


def test_text_goes_on_signs_and_above_other_objects():
    sign = render_one({"type": "sign", "box": [200, 200, 800, 800], "text": "Main St", "color": "#206040"})
    board = sign.crop((260, 260, 740, 480))
    assert count(board, lambda p: p == WHITE or near(p, WHITE, 30)) > 2000  # white letters on green
    tagged = render_one({"type": "tree", "box": [300, 100, 700, 900], "label": "Oak"})
    plain = render_one({"type": "tree", "box": [300, 100, 700, 900]})
    assert drawn_bbox(tagged)[1] < drawn_bbox(plain)[1]  # the name is above the tree


def test_backgrounds_go_behind_whatever_order_they_are_given_in():
    img, drawn, skipped, _ = draw.render(draw.normalize({"shapes": [
        {"type": "car", "box": [300, 700, 700, 900], "color": "#2266dd"},
        {"type": "road", "box": [0, 650, 1000, 950]},
        {"type": "sun", "box": [800, 50, 950, 200]},
        {"type": "sky"}, {"type": "ground"},
    ], "width": 1000, "height": 1000}))
    assert drawn == 5 and not skipped
    assert count(img, lambda p: near(p, (0x22, 0x66, 0xDD), 3)) > 3000
    assert near(img.getpixel((875, 125)), draw._OBJECTS["sun"].main, 60)
    assert img.getpixel((5, 5))[2] > 200 and img.getpixel((5, 5))[0] < 150  # blue sky at the top


def test_object_names_and_arguments_are_normalised():
    args = draw.normalize({"objects": [
        {"type": "automobile", "box": [0, 0, 10, 10]},
        {"type": "Lorry", "box": [0, 0, 10, 10], "cargo_color": "white"},
        {"type": "home", "box": [0, 0, 10, 10], "roof": "blue", "colour": "beige"},
        {"type": "human"}, {"type": "man"}, {"type": "woman"},
        {"type": "street", "sidewalk": True, "lane_count": 3},
        {"type": "lane"},
        {"type": "red car", "direction": "West"},
        {"type": "cars", "flip": True},
        {"type": "buses"}, {"type": "pine tree"}, {"type": "Traffic Light", "light": "green"},
        {"type": "tree", "style": "pine"}, {"kind": "zebra crossing"}, {"type": "speech balloon"},
        {"type": "kitten"}, {"type": "puppy", "facing": "to the left"},
        {"type": "person", "shirt": "green", "pants": [0, 0, 255], "hair": "long"},
    ], "open": "paste into paint"})
    types = [s["type"] for s in args["shapes"]]
    assert types == ["car", "truck", "house", "person", "person", "person", "road", "road", "car", "car", "bus",
                     "pine", "traffic_light", "tree", "crosswalk", "speech_bubble", "cat", "dog", "person"]
    shapes = args["shapes"]
    assert shapes[1]["secondary"] == "white"
    assert shapes[2]["secondary"] == "blue" and shapes[2]["fill"] == "beige"
    assert shapes[5]["hair_style"] == "long" and "hair_style" not in shapes[4]
    assert shapes[6]["sidewalks"] is True and shapes[6]["lanes"] == 3
    assert shapes[8]["fill"] == "red" and shapes[8]["facing"] == "left"
    assert shapes[9]["facing"] == "left" and "flip" not in shapes[9]
    assert shapes[12]["state"] == "green" and shapes[17]["facing"] == "left"
    assert shapes[18]["fill"] == "green" and shapes[18]["secondary"] == "#0000ff"
    assert shapes[18]["hair_style"] == "long" and "hair" not in shapes[18]
    assert args["open_in"] == "clipboard"
    assert draw.normalize(args) == args  # a second pass changes nothing
    assert draw.normalize({"shapes": [], "copy": True})["open_in"] == "clipboard"
    assert draw.normalize({"shapes": [], "open_in": "Paint"})["open_in"] == "paint"
    # the pine style and the woman's hair are drawn
    for style, top in (("pine", WHITE), ("round", None)):
        img, drawn, _, _ = draw.render({"shapes": [{"type": "tree", "style": style, "box": [0, 0, 1000, 1000]}],
                                        "width": 500, "height": 500})
        assert drawn == 1 and (near(img.getpixel((190, 80)), WHITE) == (top == WHITE))  # pointed or round


def test_unknown_types_list_the_objects(tmp_path):
    result = call(runner(tmp_path), {"shapes": [{"type": "spaceship", "box": [0, 0, 10, 10]},
                                                {"type": "car", "box": [100, 100, 500, 400]}], "open_in": "none"})
    # One of the two shapes could not be drawn: not done (the completion contract), and the reason lists
    # the objects that can be drawn, so the next try can use one.
    assert not result["ok"] and result["verified"] is False and result["data"]["shapes_drawn"] == 1
    reason = result["data"]["skipped"][0]["reason"]
    assert "unknown type 'spaceship'" in reason and "car" in reason and "traffic_light" in reason


def test_clipboard_puts_a_dib_on_the_clipboard_to_paste_into_paint(tmp_path, paint, fake_clipboard):
    import struct

    shapes = [{"type": "car", "box": [100, 100, 900, 900], "color": "#2266dd"}]
    result = call(runner(tmp_path), {"shapes": shapes, "width": 640, "height": 400, "open_in": "clipboard"})
    assert result["ok"] and result["data"]["copied"] is True and result["data"]["opened"] is False and not paint
    assert '"press ctrl+v"' in result["summary"] and "top-left" in result["summary"]
    img = picture(result)  # still saved as a PNG too
    formats = [fmt for fmt, _ in fake_clipboard.put]
    assert formats[0] == 8  # CF_DIB
    dib = fake_clipboard.put[0][1]
    size, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", dib, 0)
    assert (size, width, height, planes, bits, compression) == (40, 640, 400, 1, 24, 0)
    stride = (width * 3 + 3) // 4 * 4
    assert len(dib) >= 40 + stride * height
    for x, y in ((0, 399), (320, 300), (639, 0)):  # bottom-up rows, blue-green-red
        offset = 40 + (height - 1 - y) * stride + x * 3
        b, g, r = dib[offset:offset + 3]
        assert near((r, g, b), img.getpixel((x, y)), 2)


def test_clipboard_that_is_busy_still_keeps_the_picture(tmp_path, monkeypatch, paint):
    monkeypatch.setattr(clipboard, "CLIPBOARD", lambda: FakeClipboard(fail=True))
    result = call(runner(tmp_path), {"shapes": [{"type": "sun"}], "open_in": "clipboard"})
    assert result["ok"] and result["data"]["copied"] is False and Path(result["data"]["path"]).is_file()
    assert "could not be put on the clipboard" in result["summary"] and not paint


def test_practice_mode_says_it_will_use_the_clipboard(tmp_path, fake_clipboard):
    result = call(runner(tmp_path), {"shapes": [{"type": "car", "box": [0, 0, 500, 500]}], "open_in": "clipboard"},
                  mode="dry-run")
    assert result["status"] == "practice" and "clipboard" in result["summary"]
    assert not fake_clipboard.put and not (tmp_path / "Pictures" / "Voxling").exists()


# --------------------------------------------------------------------------- drawing live in Paint

import threading  # noqa: E402
import time  # noqa: E402

STREET = {"shapes": [
    {"type": "sky"},
    {"type": "building", "box": [30, 150, 200, 560], "color": "gray"},
    {"type": "tree", "box": [395, 350, 505, 560]},
    {"type": "road", "box": [0, 540, 1000, 1000], "sidewalks": True},
    {"type": "car", "box": [40, 630, 300, 770], "color": "red"},
    {"type": "car", "box": [370, 630, 630, 770], "color": "blue"},
    {"type": "car", "box": [700, 630, 960, 770], "color": "yellow"},
    {"type": "car", "box": [150, 800, 410, 940], "color": "green", "facing": "left"},
    {"type": "car", "box": [560, 800, 820, 940], "color": "white", "facing": "left"},
]}


def done_report(**kw) -> live_paint.LiveReport:
    facts = dict(ok=True, started=True, resized=True, canvas=(1211, 757), area=(0, 0, 1211, 757), ops=120,
                 done=120, colour_changes=30, seconds=12.5, hwnd=0x1234)
    facts.update(kw)
    return live_paint.LiveReport(**facts)


def test_drawing_live_in_paint_is_the_default(tmp_path, paint, live):
    live.report = done_report()
    shapes = [{"type": "car", "box": [100, 300, 900, 800], "color": "red", "wheels": "black"}]
    result = call(runner(tmp_path), {"shapes": shapes})
    assert result["ok"], result
    data = result["data"]
    assert data["drawn_in_paint"] is True and data["opened"] is False and not paint  # never opened as a file
    assert data["live"]["steps"] == 120 and data["live"]["started_paint"] is True and data["live"]["seconds"] == 12.5
    assert Path(data["path"]).is_file()  # a copy is still saved
    summary = result["summary"]
    assert "live in a new Paint window" in summary and "stroke by stroke" in summary
    assert "Do not draw it again" in summary and "1211x757" in summary and "(a car, 12.5 s)" in summary
    (args, picture, stop), = live.calls
    assert picture == (1600, 1000) and isinstance(stop, threading.Event) and not stop.is_set()
    assert args["shapes"][0]["type"] == "car"


def test_drawn_into_a_picture_already_in_paint_says_so(tmp_path, live):
    live.report = done_report(started=False, resized=False, canvas=(800, 800), area=(0, 150, 800, 500))
    result = call(runner(tmp_path), {"shapes": [{"type": "sun"}], "open_in": "paint_live"})
    assert "in the Paint window (fitted inside the picture that was already there)" in result["summary"]
    street = call(runner(tmp_path), dict(STREET))
    assert "(a sky, a building, a tree, a road, 5 cars, " in street["summary"]


def test_live_drawing_that_cannot_start_opens_the_picture_instead(tmp_path, paint, live):
    live.report = live_paint.LiveReport(ok=False, reason="classic Paint did not open (Windows 11's new Paint "
                                                         "cannot be drawn in this way)")
    result = call(runner(tmp_path), {"shapes": [{"type": "house", "box": [200, 200, 800, 900]}]})
    assert result["ok"] and result["data"]["drawn_in_paint"] is False
    assert result["data"]["opened"] is True and paint == [Path(result["data"]["path"])]
    assert "Could not draw it live in Paint (classic Paint did not open" in result["summary"]
    assert "opened in Paint instead" in result["summary"]
    assert "Windows 11" in result["data"]["live"]["why_not"]


def test_live_drawing_that_stops_part_way_says_how_far_it_got(tmp_path, monkeypatch, live):
    monkeypatch.setattr(draw, "_launch_paint", lambda path: False)
    live.report = live_paint.LiveReport(ok=False, reason="Paint stopped taking input", ops=50, done=12)
    result = call(runner(tmp_path), {"shapes": [{"type": "tree", "box": [300, 300, 600, 900]}]})
    assert result["ok"] and "after 12 of 50 steps" in result["summary"]
    assert "Paint could not be opened" in result["summary"] and "tell the user" in result["summary"]


def test_the_ways_of_showing_it_are_understood():
    for said, choice in (("draw in paint", "paint_live"), ("live", "paint_live"), ("paint_live", "paint_live"),
                         ("in paint", "paint_live"), ("Paint canvas", "paint_live"), ("watch", "paint_live"),
                         ("paint", "paint"), ("open in paint", "paint"), ("show the png", "paint"),
                         (True, "paint"), ("paste into paint", "clipboard"), ("clipboard", "clipboard"),
                         (False, "none"), ("save only", "save only")):
        assert draw.normalize({"shapes": [], "open_in": said})["open_in"] == choice, said
    assert draw.normalize({"shapes": [], "open": "none"})["open_in"] == "none"


def test_practice_mode_says_it_will_draw_in_paint(tmp_path, live):
    result = call(runner(tmp_path), {"shapes": [{"type": "car", "box": [0, 0, 500, 500]}]}, mode="dry-run")
    assert result["status"] == "practice" and "in Paint, stroke by stroke" in result["summary"]
    assert not live.calls and not (tmp_path / "Pictures" / "Voxling").exists()


def test_cancelling_stops_the_live_drawing_and_lets_go_of_the_button(monkeypatch):
    """Esc cancels the skill's task: the drawing thread is told to stop and the button is let go of."""
    posted: list[tuple[int, int]] = []
    started = threading.Event()
    finished = threading.Event()

    class Controls:
        def tool(self, name): pass

        def size(self, px): pass

        def colour(self, slot, rgb): pass

    def slow_route(args, picture, stop):
        painter = live_paint.Painter(1, Controls(), lambda h, m, w, l: posted.append((m, w)), stop=stop,
                                     pace=live_paint.Pace(move_s=0.002, step_px=1))
        started.set()
        try:
            painter.run([live_paint.Op("brush", (0, 0, 0), [(0, 0), (5000, 0)], size=3)])
        except live_paint.Stopped:
            pass
        finished.set()
        return live_paint.LiveReport(stopped=True)

    monkeypatch.setattr(draw, "_live_route", slow_route)

    async def go():
        task = asyncio.create_task(draw._draw_live({}, (100, 100)))
        await asyncio.to_thread(started.wait, 5)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    t0 = time.monotonic()
    asyncio.run(go())
    assert finished.is_set() and time.monotonic() - t0 < 3
    assert posted[1] == (live_paint.WM_LBUTTONDOWN, live_paint.MK_LBUTTON)
    assert posted[-1] == (live_paint.WM_LBUTTONUP, 0)  # the button is up at the end
    assert sum(1 for m, _ in posted if m == live_paint.WM_MOUSEMOVE) < 4000  # it stopped well before the end


# --------------------------------------------------------------------------- tracing: the picture as Paint parts

def inside(part, w, h, slack=1.0) -> bool:
    pts = list(part.points)
    if part.box is not None:
        pts += [part.box[:2], part.box[2:]]
    pts += [(x, y) for y, x1, x2 in part.runs for x in (x1, x2)]
    return all(-slack <= x <= w + slack and -slack <= y <= h + slack for x, y in pts)


def test_trace_turns_the_picture_into_flat_vector_parts():
    args = draw.normalize(dict(STREET))
    traced = draw.trace(args, (800, 500))
    assert traced.drawn == len(STREET["shapes"]) and traced.skipped == [] and traced.parts
    assert (traced.width, traced.height) == (800, 500)
    kinds = {p.kind for p in traced.parts}
    assert {"rect", "poly", "oval", "line"} <= kinds
    for part in traced.parts:
        assert inside(part, 800, 500, slack=4), part  # (Paint's plan keeps every point on the canvas)
        for colour in (part.fill, part.line):
            assert colour is None or (len(colour) == 3 and all(0 <= v <= 255 for v in colour))  # no alpha
    groups = [p.group for p in traced.parts]
    # drawn back to front: the sky first, then the road, then the cars (shapes 4 to 8)
    first = {g: groups.index(g) for g in set(groups)}
    assert first[0] < first[3] < first[4] < first[8]
    fills = {p.fill for p in traced.parts if p.group == 4}
    assert (220, 53, 53) in fills  # the red car is red


def test_trace_looks_like_the_rendered_picture():
    args = draw.normalize(dict(STREET))
    traced = draw.trace(args, (800, 500))
    img, *_ = draw.render({**args, "width": 800, "height": 500})
    diff = ImageChops.difference(img, traced.sim).convert("L")
    mean = sum(i * n for i, n in enumerate(diff.histogram())) / (800 * 500)
    assert mean < 12, mean  # flat colours and bands instead of gradients and soft shadows, otherwise the same


@pytest.mark.parametrize("kind", draw.OBJECT_TYPES)
def test_every_object_traces_inside_its_box(kind):
    traced = draw.trace(draw.normalize({"shapes": [{"type": kind, "box": [250, 250, 750, 750]}]}), (400, 400))
    assert traced.drawn == 1 and traced.parts, kind
    for part in traced.parts:
        x1, y1, x2, y2 = 100, 100, 300, 300
        pts = list(part.points) + ([part.box[:2], part.box[2:]] if part.box else [])
        assert all(x1 - 6 <= x <= x2 + 6 and y1 - 6 <= y <= y2 + 6 for x, y in pts), (kind, part)


def test_text_and_the_moon_trace_as_rows_and_a_crescent():
    traced = draw.trace(draw.normalize({"shapes": [
        {"type": "text", "text": "HI", "center": [500, 500], "size": 200, "fill": "black"},
        {"type": "moon", "box": [600, 600, 900, 900]}]}), (500, 500))
    rows = [p for p in traced.parts if p.kind == "runs"]
    assert rows and rows[0].fill == (0, 0, 0) and len(rows[0].runs) > 20
    ys = [y for y, _, _ in rows[0].runs]
    assert 200 < sum(ys) / len(ys) < 300  # around the middle of the picture
    moon = [p for p in traced.parts if p.group == 1 and p.kind == "poly"][0]
    assert moon.fill == (250, 226, 140) and moon.line is not None and len(moon.points) > 30
    xs = [x for x, _ in moon.points]
    assert 290 < min(xs) and max(xs) < 460


def test_see_through_colours_become_the_flat_colour_they_make():
    traced = draw.trace(draw.normalize({"background": "white", "shapes": [
        {"type": "rect", "box": [0, 0, 1000, 1000], "fill": "#204080"},
        {"type": "car", "box": [100, 100, 900, 900]}]}), (400, 400))
    shadow = [p for p in traced.parts if p.group == 1 and p.kind == "oval"][0]  # the car's soft shadow
    assert shadow.fill is not None
    assert all(0 < b - a < 40 for a, b in zip(shadow.fill, (0x20, 0x40, 0x80)))  # the blue, a little darker


# --------------------------------------------------------------------------- audit H3: asking before wiping a picture

def ask(r: SkillRunner, args: dict, answer: bool) -> tuple[dict, list[dict]]:
    asked: list[dict] = []

    async def confirm(request):
        asked.append(request)
        return answer

    return asyncio.run(r.call("draw.picture", args, mode="background", confirm=confirm)), asked


def test_clearing_the_picture_in_an_open_paint_asks_first(tmp_path, monkeypatch, live):
    """new_canvas makes the live route select all and delete what is in Paint: unsaved work there."""
    monkeypatch.setattr(draw, "_paint_open", lambda: True)
    live.report = done_report()
    shapes = [{"type": "house", "box": [200, 200, 800, 900]}]
    r = SkillRunner(SimpleNamespace(provider="gemini:chat", confirmations=False), home=tmp_path, registry=REGISTRY)
    for name in ("Desktop", "Documents", "Pictures"):
        (tmp_path / name).mkdir(exist_ok=True)
    result, asked = ask(r, {"shapes": shapes, "new_canvas": True}, False)
    assert len(asked) == 1 and asked[0]["kind"] == "delete"  # asked even with "Ask before risky actions" off
    assert "not saved" in asked[0]["detail"]
    assert not result["ok"] and not live.calls  # declined: Paint is not touched
    result, asked = ask(r, {"shapes": shapes, "new_canvas": True}, True)
    assert asked and result["ok"] and len(live.calls) == 1
    result, asked = ask(r, {"shapes": shapes}, False)  # drawn inside what is there: nothing is cleared
    assert not asked and result["ok"]
    result, asked = ask(r, {"shapes": shapes, "new_canvas": True, "open_in": "none"}, False)
    assert not asked and result["ok"]


def test_a_new_canvas_with_no_paint_open_asks_nothing(tmp_path, monkeypatch, live):
    monkeypatch.setattr(draw, "_paint_open", lambda: False)  # Voxling starts a new, blank Paint
    live.report = done_report()
    result, asked = ask(runner(tmp_path), {"shapes": [{"type": "sun"}], "new_canvas": True}, False)
    assert not asked and result["ok"]


def test_practice_mode_says_it_would_ask_before_clearing_paint(tmp_path, monkeypatch, live):
    monkeypatch.setattr(draw, "_paint_open", lambda: True)
    result = call(runner(tmp_path), {"shapes": [{"type": "sun"}], "new_canvas": True}, mode="dry-run")
    assert result["status"] == "practice" and "ask the user first" in result["summary"]


# --------------------------------------------------------------------------- audit H3: the user takes over

def test_a_drawing_the_user_took_over_is_reported_as_stopped_not_done(tmp_path, paint, live):
    live.report = live_paint.LiveReport(ok=False, stopped=True, took_over=True, ops=80, done=20,
                                        reason="the user took over the mouse or keyboard")
    result = call(runner(tmp_path), {"shapes": [{"type": "tree", "box": [300, 300, 600, 900]}]})
    assert not result["ok"] and result["status"] == "failed" and result["error"] == "Stopped."
    assert not paint  # the user has taken over: no other Paint window is opened on top of them
    summary = result["summary"]
    assert "Stopped" in summary and "20 of 80" in summary and "took over" in summary
    assert "Drew the picture live" not in summary
    assert Path(result["data"]["path"]).is_file() and result["data"]["drawn_in_paint"] is False


# --------------------------------------------------------------------------- audit H3: bounded work

class TooBig(BaseException):
    """A picture far larger than any canvas was asked for (BaseException: nothing swallows it)."""


@pytest.fixture
def no_huge_images(monkeypatch):
    """Pillow is never asked for an image of more than 100 million pixels (one was ~144 GB)."""
    limit = 100_000_000
    real_new, real_resize = Image.new, Image.Image.resize

    def new(mode, size, *a, **kw):
        if size[0] * size[1] > limit:
            raise TooBig(size)
        return real_new(mode, size, *a, **kw)

    def resize(self, size, *a, **kw):
        if size[0] * size[1] > limit:
            raise TooBig(size)
        return real_resize(self, size, *a, **kw)

    monkeypatch.setattr(Image, "new", new)
    monkeypatch.setattr(Image.Image, "resize", resize)


@pytest.mark.parametrize("shape", [
    {"type": "sky", "center": [500, 500], "radius": 40000},
    {"type": "moon", "center": [500, 500], "radius": 40000},
    {"type": "ground", "center": [500, 500], "size": 90000},
])
def test_huge_objects_are_clamped_to_the_canvas(shape, no_huge_images):
    t0 = time.monotonic()
    img, drawn, skipped, _ = draw.render(draw.normalize({"shapes": [shape]}))
    assert drawn == 1 and not skipped and time.monotonic() - t0 < 5
    traced = draw.trace(draw.normalize({"shapes": [shape]}), (800, 500))
    assert traced.drawn == 1 and time.monotonic() - t0 < 8


def test_a_huge_arc_is_a_bounded_number_of_points():
    t0 = time.monotonic()
    traced = draw.trace(draw.normalize({"shapes": [{"type": "arc", "center": [500, 500], "radius": 50000}]}),
                        (1600, 1000))
    assert traced.drawn == 1
    assert sum(len(p.points) for p in traced.parts) <= 1000
    ops = live_paint.plan(traced.parts, (0, 0, 1600, 1000))
    assert sum(len(op.path) for op in ops) <= 1000 and time.monotonic() - t0 < 3


def test_huge_text_asks_for_a_bounded_font(monkeypatch):
    asked: list[int] = []
    real = draw.font

    def small_font(size, bold=False, arabic=False):
        asked.append(size)
        return real(12, bold, arabic)  # never really made at the size asked

    monkeypatch.setattr(draw, "font", small_font)
    draw.render(draw.normalize({"shapes": [{"type": "text", "text": "Hi", "center": [500, 500],
                                            "size": 1000000}]}))
    assert asked and max(asked) <= 3 * 1000  # at most the canvas's height (1000 on the grid, 3x supersampled)


def test_huge_and_long_text_is_drawn_quickly_and_fits():
    t0 = time.monotonic()
    img, drawn, skipped, _ = draw.render(draw.normalize({"shapes": [
        {"type": "text", "text": "W" * 500, "center": [500, 500], "size": 1000000}]}))
    assert drawn == 1 and time.monotonic() - t0 < 10
    traced = draw.trace(draw.normalize({"shapes": [
        {"type": "text", "text": "W" * 500, "center": [500, 500], "size": 1000000}]}), (800, 500))
    assert traced.drawn == 1 and time.monotonic() - t0 < 20


def test_huge_line_widths_are_clamped(monkeypatch):
    from PIL import ImageDraw

    widths: list[float] = []
    real = ImageDraw.ImageDraw.rectangle

    def record(self, xy, fill=None, outline=None, width=1):
        widths.append(width)
        return real(self, xy, fill=fill, outline=outline, width=min(int(width), 50))  # never the huge one

    monkeypatch.setattr(ImageDraw.ImageDraw, "rectangle", record)
    draw.render(draw.normalize({"shapes": [{"type": "rect", "box": [100, 100, 900, 900], "width": 100000,
                                            "outline": "red", "fill": "none"}]}))
    assert widths and max(widths) <= 3 * 250


def test_a_thin_stretched_object_is_a_bounded_number_of_parts():
    t0 = time.monotonic()
    traced = draw.trace(draw.normalize({"shapes": [{"type": "grass", "box": [0, 0, 1000, 3]}]}), (1600, 1000))
    assert traced.drawn == 1 and 0 < len(traced.parts) <= draw.MAX_PARTS_PER_SHAPE  # was 8,207
    img, drawn, *_ = draw.render(draw.normalize({"shapes": [{"type": "grass", "box": [0, 0, 1000, 3]}]}))
    assert drawn == 1 and time.monotonic() - t0 < 3


def test_a_picture_has_a_bounded_number_of_parts_in_all():
    shapes = [{"type": "grass", "box": [0, i * 5, 1000, i * 5 + 3]} for i in range(200)]
    t0 = time.monotonic()
    traced = draw.trace(draw.normalize({"shapes": shapes}), (1600, 1000))
    assert len(traced.parts) <= draw.MAX_PARTS
    ops = live_paint.schedule(live_paint.plan(traced.parts, (0, 0, 1600, 1000)))
    assert len(ops) <= live_paint.MAX_OPS and time.monotonic() - t0 < 15
    assert any("simplified" in w for w in traced.warnings)
