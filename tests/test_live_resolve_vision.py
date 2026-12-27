"""The resolver's eyes: text read on the window (OCR), numbered marks, the vision model's answers and the
zoomed second look. Fake OCR, fake capture and a fake provider: nothing here sees the real screen."""
from __future__ import annotations

import asyncio
import io
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from voxling.brain.live import resolve as R
from voxling.brain.live.resolve import (
    MARK_COLOR, Mark, NotFound, Observation, Resolver, View, build_marks, ocr_labels, ocr_languages, parse_answer,
    render_marks,
)
from voxling.core.types import Element, ElementTable, Frame, WindowInfo
from voxling.win.ocr import OcrLine, OcrResult, OcrWord

DISPLAY = (0, 0, 2560, 1440)
WINDOW = (200, 100, 1000, 600)  # screen px; on the 1280 x 720 frame: (100, 50, 500, 300)


def word(text, x, y, w=None, h=16):
    return OcrWord(text, (x, y, x + (w or 9 * len(text)), y + h))


def ln(*words):
    boxes = [w.box for w in words]
    return OcrLine(" ".join(w.text for w in words),
                   (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)),
                   list(words))


def jpeg(size=(1280, 720), color=(240, 240, 240)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def frame(data=None):
    return Frame(jpeg=data if data is not None else jpeg(), width=1280, height=720, region=DISPLAY, display_id=1, seq=1)


def el(n, role, name="", rect=(0, 0, 10, 10)):
    """An element with ``rect`` in frame px."""
    sr = (rect[0] * 2, rect[1] * 2, rect[2] * 2, rect[3] * 2)
    return Element(n=n, role=role, name=name, rect=rect, screen_rect=sr, actions=frozenset({"invoke"}))


class FakeOcr:
    def __init__(self, lines):
        self.lines = lines
        self.calls = []

    def __call__(self, image, languages=(), *, scale=None):
        self.calls.append((image.size, tuple(languages), scale))
        return OcrResult(list(self.lines), image.width, image.height, "en-US")


class Grabber:
    """Full-resolution "screen": a plain picture of the size asked for."""

    def __init__(self):
        self.rects = []

    def __call__(self, rect, display_id=0):
        self.rects.append(rect)
        return Image.new("RGB", (rect[2], rect[3]), (250, 250, 250))


class FakeProvider:
    def __init__(self, replies, space="norm1000"):
        self.replies = list(replies)
        self.coordinate_space = space
        self.asked = []  # (system, user text, picture size, effort)
        self.closed = 0

    async def stream(self, messages, *, max_tokens=0, effort=""):
        try:
            size = Image.open(io.BytesIO(messages[1].images[0])).size
        except Exception:
            size = None  # the frame as it is (a test double)
        self.asked.append((messages[0].text, messages[1].text, size, effort))
        yield self.replies.pop(0) if self.replies else "none"

    async def aclose(self):
        self.closed += 1


def make(lines=(), replies=("none",), *, space="norm1000", grab=True, spec="gemini:gemini-3.5-flash-lite"):
    provider = FakeProvider(replies, space)
    specs = []

    def make_provider(s):
        specs.append(s)
        return provider

    ocr = FakeOcr(lines)
    r = Resolver(make_provider=make_provider, fast_spec=lambda p: spec, settings=SimpleNamespace(provider="gemini:x"),
                 grab=Grabber() if grab else None, ocr=ocr)
    return r, provider, ocr, specs


def obs(table=None, data=None, window=WINDOW):
    win = WindowInfo(hwnd=5, pid=1, app="app", title="App", rect=window) if window else None
    return Observation(frame=frame(data), table=ElementTable(elements=table) if table is not None else None,
                       window=win, t=0.0)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- the words to look for


def test_ocr_labels_drop_articles_roles_and_places_but_keep_real_labels():
    assert ocr_labels("the Sign in link") == ["sign in link", "sign in"]
    assert ocr_labels('the "Save as" button') == ["Save as"]
    assert ocr_labels("Last name")[0] == "last name"
    assert "cut" in ocr_labels("the Cut button in the ribbon")
    assert "ln 12 col 4" in ocr_labels("Ln 12, Col 4 in the status bar")
    assert ocr_labels("button that says Continue")[-1] == "continue"
    assert ocr_labels("the") == []
    assert ocr_languages("زر حفظ") == ("ar",) and ocr_languages("Save") == ()


# --------------------------------------------------------------------------- step 2: text read on the window


def test_words_read_once_on_the_window_are_the_target_without_a_model():
    lines = [ln(word("Welcome", 20, 20)), ln(word("Submit", 400, 500, w=60))]
    r, provider, ocr, _ = make(lines)
    o = obs()
    t = run(r.resolve("Submit button", o))
    assert t.via == "ocr" and t.element is None
    # (430, 508) in the 1000 x 600 window picture -> screen (630, 608) -> frame (315, 304)
    assert t.point == (315, 304)
    assert provider.asked == [], "no model was asked"
    assert r.grab.rects == [WINDOW], "the window, at full resolution"
    assert ocr.calls == [((1000, 600), (), None)]


def test_a_cut_of_the_frame_is_read_enlarged_when_there_is_no_full_resolution_capture():
    r, provider, ocr, _ = make([ln(word("Submit", 200, 250, w=30, h=8))], grab=False)
    t = run(r.resolve("Submit", obs()))
    assert t.via == "ocr" and ocr.calls == [((500, 300), (), 2.0)]
    assert t.point == (100 + 215, 50 + 254)


def test_words_on_a_control_resolve_to_the_control():
    button = el(1, "button", "", rect=(300, 290, 60, 24))  # frame px; the words sit on it
    r, provider, ocr, _ = make([ln(word("Submit", 420, 485, w=60))])
    t = run(r.resolve("Submit", obs([button])))
    assert t.element is button and t.via == "ocr"


def test_ambiguous_words_go_to_the_model_as_marks():
    lines = [ln(word("Save", 20, 200)), ln(word("Save", 600, 400))]
    r, provider, ocr, _ = make(lines, ["mark 2"])
    t = run(r.resolve("Save", obs()))
    assert t.via == "model" and len(provider.asked) == 1
    system, user, size, effort = provider.asked[0]
    assert "mark N" in system and 'Marks: 1 text "Save"; 2 text "Save"' in user
    assert size == (1000, 600) and effort == "minimal"
    # mark 2 is the second "Save": (618, 408) in the window picture -> frame (100 + 309, 50 + 204)
    assert t.point == (409, 254)


def test_one_clearly_best_match_is_taken():
    # the only exact whole line, the only one written as described, the n-th for "the second ..."
    r, _, _, _ = make([ln(word("Click", 20, 20), word("notes.txt", 80, 20)), ln(word("notes.txt", 20, 300))])
    assert run(r.resolve("notes.txt", obs())).point[1] == 50 + 154
    r, _, _, _ = make([ln(word("File", 10, 5)), ln(word("Open", 10, 300), word("the", 60, 300), word("file", 100, 300))])
    assert run(r.resolve("File menu", obs())).point == (100 + 14, 50 + 6)
    r, _, _, _ = make([ln(word("Delete", 20, 100)), ln(word("Delete", 20, 300))])
    assert run(r.resolve("the second Delete button", obs())).point[1] == 50 + 154
    two = [ln(word("OK", 20, 100, w=20)), ln(word("OK", 600, 400, w=20))]
    button = el(1, "button", "", rect=(395, 245, 30, 20))  # only the second "OK" is on a button
    r, _, _, _ = make(two)
    assert run(r.resolve("OK button", obs([button]))).element is button


def test_a_field_is_never_its_label():
    r, provider, _, _ = make([ln(word("Email", 20, 100))], ["none"])
    with pytest.raises(NotFound):
        run(r.resolve("Email field", obs()))
    assert provider.asked, "the words went to the model instead"
    assert 'text "Email"' in provider.asked[0][1]


def test_arabic_descriptions_are_read_with_arabic_ocr():
    r, provider, ocr, _ = make([])
    with pytest.raises(NotFound):
        run(r.resolve("زر حفظ", obs()))
    assert ocr.calls[0][1] == ("ar",)


def test_a_stuck_ocr_does_not_hold_up_the_lookup(monkeypatch):
    monkeypatch.setattr(R, "OCR_TIMEOUT_S", 0.05)
    let_go = threading.Event()
    reads: list[int] = []

    def slow(image, languages=(), *, scale=None):
        reads.append(1)
        let_go.wait(10)  # stuck until the lookup is back
        return OcrResult([], 1, 1, "")

    r, provider, _, _ = make(replies=["box 400 400 600 600"])
    r._ocr = slow

    async def main():
        started = time.perf_counter()
        try:
            t = await r.resolve("the blue square", obs())
            return t, time.perf_counter() - started
        finally:
            let_go.set()

    t, took = run(main())
    assert t.via == "model" and took < 5.0, "OCR is given up on, not waited for"
    assert len(reads) == 1, "and not tried twice for one picture"


# --------------------------------------------------------------------------- step 4: the vision model


def test_a_box_answer_maps_from_the_window_crop_to_the_frame():
    r, provider, _, specs = make(replies=["box 400 400 600 600"])
    t = run(r.resolve("the blue square", obs()))
    # the middle of the box is the middle of the window: frame (100 + 250, 50 + 150)
    assert t.point == (350, 200) and t.via == "model"
    assert specs == ["gemini:gemini-3.5-flash-lite"], "the fast model looks first"
    assert "box X1 Y1 X2 Y2" in provider.asked[0][0] and "mark N" not in provider.asked[0][0]
    assert provider.closed == 1


def test_a_mark_answer_on_a_control_gives_the_control():
    icons = [el(1, "button", "", rect=(110, 60, 12, 12)), el(2, "button", "", rect=(130, 60, 12, 12))]
    r, provider, _, _ = make(replies=["2"])
    t = run(r.resolve("gear icon", obs(icons)))
    assert t.element is icons[1] and t.via == "model"
    assert "Marks: 1 button; 2 button" in provider.asked[0][1]


def test_a_tiny_answer_gets_a_zoomed_second_look():
    r, provider, _, _ = make(replies=["box 100 100 110 110", "box 480 480 520 520"])
    t = run(r.resolve("the small purple dot", obs()))
    assert len(provider.asked) == 2
    _, user, size, _ = provider.asked[1]
    assert "close-up" in user and size == (840, 840)
    # first answer: (105, 63) in the window picture; the close-up (280 px around it, shown 3x) moves
    # it to its middle: x 0 + 140 = 140, y 0 + 140 = 140 -> frame (100 + 70, 50 + 70)
    assert t.point == (170, 120)


def test_a_zoomed_look_that_finds_nothing_keeps_the_first_answer():
    r, provider, _, _ = make(replies=["box 500 500 510 510", "none"])
    t = run(r.resolve("tiny icon", obs()))
    assert len(provider.asked) == 2 and t.point == (100 + 252, 50 + 151)


def test_nothing_in_the_window_gets_a_second_look_at_the_whole_screen_with_the_stronger_model(monkeypatch):
    monkeypatch.setattr(R, "STRONGER_VISION", {"gemini:gemini-3.5-flash-lite": "gemini:gemini-3.5-flash"})
    r, provider, _, specs = make(replies=["none", "box 0 960 40 1000"])
    t = run(r.resolve("the weather widget", obs()))
    assert [a[2] for a in provider.asked] == [(1000, 600), (1600, 900)], "window first, then the screen"
    assert specs == ["gemini:gemini-3.5-flash-lite", "gemini:gemini-3.5-flash"]
    assert r.grab.rects == [WINDOW, DISPLAY] and provider.closed == 2
    # (20, 980) on the 1600 x 900 picture of the 2560 x 1440 display -> frame (25, 705)
    assert t.point == (25, 705)


def test_with_nothing_stronger_the_same_picture_is_not_asked_twice(monkeypatch):
    monkeypatch.setattr(R, "STRONGER_VISION", {})
    r, provider, _, _ = make(replies=["none", "box 0 960 40 1000"])
    with pytest.raises(NotFound):
        run(r.resolve("the purple elephant", obs(window=None)))
    assert len(provider.asked) == 1


def test_a_second_look_that_cannot_finish_in_time_is_not_started(monkeypatch):
    monkeypatch.setattr(R, "LOCATE_TIMEOUT_S", 1.0)
    r, provider, _, _ = make(replies=["none", "box 0 960 40 1000"])
    with pytest.raises(NotFound):
        run(r.resolve("the weather widget", obs()))
    assert len(provider.asked) == 1


def test_taskbar_targets_look_at_the_whole_screen_first():
    r, provider, _, _ = make(replies=["box 0 960 40 1000"])
    t = run(r.resolve("the Start button on the taskbar", obs()))
    assert [a[2] for a in provider.asked] == [(1600, 900)] and t.point == (25, 705)


def test_pixel_providers_get_the_picture_size_and_answer_in_its_pixels():
    r, provider, _, _ = make(replies=["box 480 280 520 320"], space="pixels", spec="anthropic:claude-haiku-5-5")
    t = run(r.resolve("the blue square", obs()))
    assert "The picture is 1000 x 600 pixels." in provider.asked[0][1]
    assert provider.asked[0][3] == "low"
    assert t.point == (350, 200)


def test_an_undecodable_frame_falls_back_to_the_frame_as_it_is():
    r, provider, ocr, _ = make(replies=["500 500"], grab=False)
    t = run(r.resolve("blue logo", obs(data=b"jpeg")))
    assert t.point == (640, 360) and t.via == "model"
    assert len(provider.asked) == 1 and provider.asked[0][2] is None and ocr.calls == []


def test_the_stronger_model_is_only_the_listed_one(monkeypatch):
    monkeypatch.setattr(R, "STRONGER_VISION", {"gemini:gemini-3.5-flash-lite": "gemini:gemini-3.5-flash"})
    r, _, _, _ = make()
    assert r.vision_spec() == "gemini:gemini-3.5-flash-lite" and r.stronger_spec() == "gemini:gemini-3.5-flash"
    r, _, _, _ = make(spec="openai:gpt-6-luna")
    assert r.vision_spec() == r.stronger_spec() == "openai:gpt-6-luna"


def test_locate_still_returns_a_point():
    r, _, _, _ = make(replies=["box 400 400 600 600"])
    assert run(r.locate("the blue square", obs())) == (350, 200)


# --------------------------------------------------------------------------- answers


@pytest.mark.parametrize("reply, marks, expected", [
    ("mark 7", 9, ("mark", 7)),
    ("Mark 7.", 9, ("mark", 7)),
    ("#3", 5, ("mark", 3)),
    ("[3]", 5, ("mark", 3)),
    ("3", 5, ("mark", 3)),
    ("3", 0, None),
    ("mark 12", 5, None),
    ("box 10 20 30 40", 0, ("box", 10.0, 20.0, 30.0, 40.0)),
    ("10, 20, 30, 40", 3, ("box", 10.0, 20.0, 30.0, 40.0)),
    ("box 30 40 10 20", 0, ("box", 10.0, 20.0, 30.0, 40.0)),
    ("512 300", 0, ("point", 512.0, 300.0)),
    ("(512, 300)", 4, ("point", 512.0, 300.0)),
    ('```json\n[{"box_2d": [100, 750, 223, 827], "label": "x"}]\n```', 0, ("box", 750.0, 100.0, 827.0, 223.0)),
    ("none", 4, None),
    ("None - it is not visible", 4, None),
    ("", 4, None),
    ("-5 10", 0, None),
])
def test_parse_answer(reply, marks, expected):
    assert parse_answer(reply, marks) == expected


@pytest.mark.parametrize("reply, marks", [
    ("The 2nd button among 40 marks", 40),
    ("The 2nd button among 40 marks", 0),
    ("I think it is the 3rd icon from the left, about 200 px wide.", 9),
    ("It might be near 512 300 but I am not sure", 0),
    ("There are 12 items; item 4 looks like a 10 by 20 box", 0),
    ("Step 1: look at the toolbar. Step 2: the save icon is at 30 40", 0),
])
def test_prose_with_incidental_numbers_is_not_an_answer(reply, marks):
    assert parse_answer(reply, marks) is None


@pytest.mark.parametrize("reply, marks, expected", [
    ("box: [10, 20, 30, 40]", 0, ("box", 10.0, 20.0, 30.0, 40.0)),
    ("Answer: box 10 20 30 40", 0, ("box", 10.0, 20.0, 30.0, 40.0)),
    ("**box 10 20 30 40**", 0, ("box", 10.0, 20.0, 30.0, 40.0)),
    ("x=512, y=300", 0, ("point", 512.0, 300.0)),
    ("point 512 300", 0, ("point", 512.0, 300.0)),
    ("Mark 7: the Save button", 9, ("mark", 7)),
])
def test_real_answer_formats_still_parse(reply, marks, expected):
    assert parse_answer(reply, marks) == expected


# --------------------------------------------------------------------------- marks


def test_marks_put_candidates_and_matching_words_first_and_name_unnamed_controls():
    image = Image.new("RGB", (1000, 600), "white")
    view = View(image, (100, 50, 500, 300), full_res=True)
    view.ocr = OcrResult([ln(word("Send", 420, 486, w=40)), ln(word("Hello", 600, 100)),
                          ln(word("Send", 20, 300, w=40))], 1000, 600, "en-US")
    send_button = el(1, "button", "", rect=(300, 290, 40, 20))
    other = el(2, "link", "Help", rect=(110, 60, 30, 10))
    marks = build_marks(view, "Send", ElementTable(elements=[send_button, other]), frame(), candidates=[other])
    labels = [m.label for m in marks]
    assert labels[0] == 'link "Help"', "the table's candidates come first"
    assert sorted(labels[1:3]) == ['button "Send"', 'text "Send"'], "then the words, as the control they are on"
    assert next(m for m in marks if m.label == 'button "Send"').element is send_button
    assert 'text "Hello"' in labels and labels.count('button "Send"') == 1
    assert [m.n for m in marks] == list(range(1, len(marks) + 1))
    assert len(build_marks(view, "Send", None, frame(), limit=2)) == 2


def test_rendered_marks_are_numbered_beside_the_thing_not_over_it():
    image = Image.new("RGB", (2000, 1000), "white")
    marks = [Mark(1, (400, 400, 600, 440), 'text "Submit"'), Mark(2, (1200, 100, 1240, 140), "button")]
    data, s = render_marks(image, marks)
    pic = Image.open(io.BytesIO(data)).convert("RGB")
    assert pic.size == (1600, 800) and s == 0.8
    # the inside of each box is untouched (words stay readable) ...
    for m in marks:
        cx, cy = (m.box[0] + m.box[2]) / 2 * s, (m.box[1] + m.box[3]) / 2 * s
        assert min(pic.getpixel((int(cx), int(cy)))) > 230
    # ... the outline and a tag in the mark colour sit around it
    x1, y1 = int(400 * s), int(400 * s)
    left = [pic.getpixel((x, int(420 * s))) for x in range(x1 - 25, x1 - 3)]
    assert any(abs(p[0] - MARK_COLOR[0]) < 40 and p[1] < 60 and abs(p[2] - MARK_COLOR[2]) < 40 for p in left)
    plain, s2 = render_marks(Image.new("RGB", (800, 600), "white"), [])
    assert Image.open(io.BytesIO(plain)).size == (800, 600) and s2 == 1.0


def test_voxlings_own_capture_is_read_at_full_resolution_and_nothing_else_is():
    from voxling.win.capture import ScreenCapture

    class Synthetic(ScreenCapture):  # never touches the real screen
        def __init__(self):
            super().__init__()
            self.asked = []

        def _grab_raw(self, display):
            self.asked.append((display.id, display.rect))
            return bytes([10, 20, 30, 0]) * (display.width * display.height)  # B, G, R, X

    cap = Synthetic()
    r = Resolver(make_provider=lambda s: None, fast_spec=lambda p: p, settings=SimpleNamespace(provider="x"),
                 capture=cap, ocr=None)
    img = r.grab((200, 100, 40, 30), 1)
    assert img.size == (40, 30) and img.getpixel((5, 5)) == (30, 20, 10)
    assert cap.asked == [(1, (200, 100, 40, 30))]
    other = Resolver(make_provider=lambda s: None, fast_spec=lambda p: p, settings=SimpleNamespace(provider="x"),
                     capture=SimpleNamespace(grab=lambda *a, **k: None), ocr=None)
    assert other.grab is None, "a test double or another backend: the frame is used instead"


def test_a_model_on_this_pc_gets_a_smaller_picture():
    r, provider, _, _ = make(replies=["120 80"], space="pixels", spec="ollama:qwen3-vl:8b")
    provider.name = "ollama:qwen3-vl:8b"
    run(r.resolve("the clock on the taskbar", obs()))
    assert provider.asked[0][2] == (1280, 720) and provider.asked[0][3] == "low"
