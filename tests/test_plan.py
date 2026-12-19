from __future__ import annotations

import pytest

from voxling.core import plan
from voxling.core.commands import parse_line
from voxling.core.plan import plan_events, target_point
from voxling.core.types import Command, CommandError, Element, ElementTable, Frame, InputEvent

# A 1280x720 frame of a 2560x1440 display whose top-left is at (-2560, 0):
# one frame pixel is two screen pixels, and screen x is negative.
FRAME = Frame(jpeg=b"", width=1280, height=720, region=(-2560, 0, 2560, 1440))
SEND = Element(n=1, role="button", name="Send", rect=(100, 100, 80, 30), screen_rect=(-2360, 200, 160, 60))
FIELD = Element(n=2, role="field", name="Message", rect=(100, 200, 400, 30), screen_rect=(-2360, 400, 800, 60))
GONE = Element(n=3, role="button", name="Hidden", rect=(0, 0, 0, 0), screen_rect=(0, 0, 0, 0))
TABLE = ElementTable(elements=[SEND, FIELD, GONE])
SEND_CENTRE = (-2280, 230)
FIELD_CENTRE = (-1960, 430)


def events(line: str, *, frame=FRAME, table=TABLE, cursor=None) -> list[InputEvent]:
    return plan_events(parse_line(line), frame, table, cursor=cursor)


def kinds(evs: list[InputEvent]) -> list[str]:
    return [e.kind for e in evs]


def no_sleep(evs: list[InputEvent]) -> list[InputEvent]:
    return [e for e in evs if e.kind != "sleep"]


# --------------------------------------------------------------------------- target_point


def test_target_point_for_an_element_is_its_screen_centre():
    assert target_point(parse_line("click #1"), FRAME, TABLE) == SEND_CENTRE
    assert target_point(parse_line("click #1"), None, TABLE) == SEND_CENTRE


def test_target_point_for_coordinates_uses_the_frame():
    assert target_point(parse_line("click 100 100"), FRAME, None) == FRAME.to_screen(100, 100) == (-2359, 201)
    assert target_point(parse_line("drag 0 0 100 100"), FRAME, None) == FRAME.to_screen(0, 0)


@pytest.mark.parametrize("line", ["click", "press enter", 'type "x"', 'say "hi"', "wait 100", "scroll 0 3", "clear"])
def test_target_point_is_none_without_a_target(line):
    assert target_point(parse_line(line), FRAME, TABLE) is None


@pytest.mark.parametrize("line, frame, table", [
    ("click 100 100", None, TABLE),
    ("click 5000 100", FRAME, TABLE),
    ("click #1", FRAME, None),
    ("click #99", FRAME, TABLE),
    ("click #3", FRAME, TABLE),
])
def test_target_point_never_raises(line, frame, table):
    assert target_point(parse_line(line), frame, table) is None


# --------------------------------------------------------------------------- clicks


def test_click_is_move_sleep_down_sleep_up():
    evs = events("click 100 100")
    x, y = FRAME.to_screen(100, 100)
    assert kinds(evs) == ["mouse_move", "sleep", "mouse_down", "sleep", "mouse_up"]
    assert all((e.x, e.y) == (x, y) for e in no_sleep(evs))
    assert all(e.button == "left" for e in no_sleep(evs))
    assert all(0 < e.ms <= 100 for e in evs if e.kind == "sleep")


def test_click_on_an_element_goes_to_its_centre_without_a_frame():
    evs = events("click #1", frame=None)
    assert {(e.x, e.y) for e in no_sleep(evs)} == {SEND_CENTRE}


@pytest.mark.parametrize("line, button", [("click 5 5 right", "right"), ("click #1 middle", "middle")])
def test_click_button(line, button):
    assert {e.button for e in events(line) if e.kind in ("mouse_down", "mouse_up")} == {button}


def test_click_count_repeats_down_up():
    evs = events("click 5 5 x3")
    assert kinds(no_sleep(evs)) == ["mouse_move"] + ["mouse_down", "mouse_up"] * 3


def test_double_is_two_clicks_about_80_ms_apart():
    evs = events("double #1")
    assert kinds(no_sleep(evs)) == ["mouse_move", "mouse_down", "mouse_up", "mouse_down", "mouse_up"]
    first_up = kinds(evs).index("mouse_up")
    gap = evs[first_up + 1]
    assert gap.kind == "sleep" and 50 <= gap.ms <= 120
    assert events("double 5 5") == events("click 5 5 x2")


def test_bare_click_acts_at_the_cursor_without_moving():
    evs = events("click", cursor=(40, 50))
    assert kinds(evs) == ["mouse_down", "sleep", "mouse_up"]
    assert {(e.x, e.y) for e in no_sleep(evs)} == {(40, 50)}
    assert kinds(no_sleep(events("double", cursor=(40, 50)))) == ["mouse_down", "mouse_up"] * 2
    assert {e.button for e in no_sleep(events("click right", cursor=(1, 2)))} == {"right"}


@pytest.mark.parametrize("line", ["click", "double", "click right x2", "scroll 0 3"])
def test_bare_pointer_commands_need_the_cursor(line):
    with pytest.raises(CommandError, match="pointer"):
        events(line, cursor=None)


# --------------------------------------------------------------------------- move, drag, scroll


def test_move():
    assert events("move 100 100") == [InputEvent("mouse_move", *FRAME.to_screen(100, 100))]
    assert events("move #2") == [InputEvent("mouse_move", *FIELD_CENTRE)]


def test_drag_shape():
    evs = events("drag 100 100 500 300")
    start, end = FRAME.to_screen(100, 100), FRAME.to_screen(500, 300)
    moving = no_sleep(evs)
    assert kinds(moving) == ["mouse_move", "mouse_down"] + ["mouse_move"] * (plan.DRAG_STEPS + 1) + ["mouse_up"]
    assert (moving[0].x, moving[0].y) == start and (moving[1].x, moving[1].y) == start
    assert (moving[-2].x, moving[-2].y) == end and (moving[-1].x, moving[-1].y) == end
    assert 8 <= plan.DRAG_STEPS <= 14


def test_drag_moves_monotonically_and_eases():
    evs = events("drag 100 100 500 300")
    xs = [e.x for e in evs if e.kind == "mouse_move"][1:]
    ys = [e.y for e in evs if e.kind == "mouse_move"][1:]
    assert xs == sorted(xs) and ys == sorted(ys)
    steps = [b - a for a, b in zip(xs, xs[1:])]
    assert steps[0] < max(steps) and steps[-1] < max(steps)  # slow start, slow finish
    between = [e for e in evs[evs.index(next(e for e in evs if e.kind == "mouse_down")):] if e.kind == "sleep"]
    assert len(between) >= plan.DRAG_STEPS and all(e.ms > 0 for e in between)


def test_drag_right_to_left():
    xs = [e.x for e in events("drag 500 300 100 100") if e.kind == "mouse_move"][1:]
    assert xs == sorted(xs, reverse=True)


def test_scroll_at_a_point_moves_there_first():
    evs = events("scroll 100 100 0 3")
    x, y = FRAME.to_screen(100, 100)
    assert evs[0] == InputEvent("mouse_move", x, y)
    wheel = [e for e in evs if e.kind == "scroll"]
    assert len(wheel) == 3 and all((e.x, e.y, e.dx, e.dy) == (x, y, 0, 1) for e in wheel)


def test_scroll_directions_keep_their_sign():
    assert sum(e.dy for e in events("scroll 5 5 0 -4")) == -4
    assert sum(e.dx for e in events("scroll 5 5 -2 0")) == -2
    assert sum(e.dx for e in events("scroll 5 5 3 0")) == 3


def test_scroll_both_axes_and_large_amounts_sum_exactly():
    evs = [e for e in events("scroll #2 7 -100") if e.kind == "scroll"]
    assert len(evs) == plan.SCROLL_MAX_STEPS
    assert sum(e.dx for e in evs) == 7 and sum(e.dy for e in evs) == -100
    assert all(e.dy <= 0 and e.dx >= 0 for e in evs)
    assert {(e.x, e.y) for e in evs} == {FIELD_CENTRE}


def test_bare_scroll_uses_the_cursor_and_does_not_move():
    evs = events("scroll 0 2", cursor=(7, 8))
    assert kinds(no_sleep(evs)) == ["scroll", "scroll"]
    assert {(e.x, e.y) for e in no_sleep(evs)} == {(7, 8)}


@pytest.mark.parametrize("total, steps", [(0, 1), (1, 1), (5, 5), (-5, 5), (100, 20), (-37, 20), (3, 20)])
def test_split_evenly(total, steps):
    parts = plan._split_evenly(total, steps)
    assert len(parts) == steps and sum(parts) == total
    assert max(parts) - min(parts) <= 1


# --------------------------------------------------------------------------- keyboard


def test_type_is_text_events():
    assert events('type "hello"') == [InputEvent("text", text="hello")]


def test_type_chunks_long_text_losslessly():
    text = "".join(chr(0x61 + i % 26) for i in range(1050)) + " مرحبا \U0001f600"
    evs = plan_events(Command("type", text=text), None, None)
    assert kinds(evs) == ["text"] * 6
    assert all(len(e.text) <= plan.TYPE_CHUNK for e in evs)
    assert "".join(e.text for e in evs) == text


def test_type_into_an_element_clicks_it_first():
    evs = events('type #2 "hi"')
    assert kinds(no_sleep(evs)) == ["mouse_move", "mouse_down", "mouse_up", "text"]
    assert (evs[0].x, evs[0].y) == FIELD_CENTRE
    assert evs[-1].text == "hi" and evs[-2].kind == "sleep"


def test_focus_clicks_the_element_centre():
    evs = events("focus #2")
    assert kinds(no_sleep(evs)) == ["mouse_move", "mouse_down", "mouse_up"]
    assert {(e.x, e.y) for e in no_sleep(evs)} == {FIELD_CENTRE}


def test_press_downs_in_order_and_ups_in_reverse():
    evs = events("press ctrl+shift+t")
    assert [(e.kind, e.key) for e in evs] == [
        ("key_down", "ctrl"), ("key_down", "shift"), ("key_down", "t"),
        ("key_up", "t"), ("key_up", "shift"), ("key_up", "ctrl"),
    ]
    assert [(e.kind, e.key) for e in events("press enter")] == [("key_down", "enter"), ("key_up", "enter")]


def test_press_needs_no_frame_table_or_cursor():
    assert len(plan_events(parse_line("press alt+f4"), None, None)) == 4


def test_hold_and_release_keys():
    assert events("hold shift") == [InputEvent("key_down", key="shift")]
    assert events("release shift") == [InputEvent("key_up", key="shift")]
    assert [e.key for e in events("hold ctrl+shift")] == ["ctrl", "shift"]
    assert [e.key for e in events("release ctrl+shift")] == ["shift", "ctrl"]


def test_hold_and_release_mouse():
    assert events("hold mouse", cursor=(3, 4)) == [InputEvent("mouse_down", 3, 4, button="left")]
    assert events("release mouse right", cursor=(3, 4)) == [InputEvent("mouse_up", 3, 4, button="right")]
    assert events("hold mouse middle") == [InputEvent("mouse_down", None, None, button="middle")]


def test_wait_is_one_sleep():
    assert events("wait 250") == [InputEvent("sleep", ms=250)]


# --------------------------------------------------------------------------- not input, and errors


@pytest.mark.parametrize("line", [
    'open "Notepad"', 'say "hi"', 'ask "which?"', 'done "ok"', "done", "point 5 5", 'point #99 "x"',
    "circle 5 5 3", "arrow 1 2 3 4", "highlight 1 2 3 4", "highlight #99", "clear",
])
def test_commands_that_are_not_input_plan_nothing(line):
    assert plan_events(parse_line(line), None, None) == []


@pytest.mark.parametrize("line, frame, table, message", [
    ("click 100 100", None, TABLE, "no screenshot"),
    ("move 100 100", None, TABLE, "no screenshot"),
    ("drag 1 2 3 4", None, TABLE, "no screenshot"),
    ("scroll 5 5 0 1", None, TABLE, "no screenshot"),
    ("click 1280 100", FRAME, TABLE, "outside"),
    ("click 100 720", FRAME, TABLE, "outside"),
    ("drag 10 10 5000 10", FRAME, TABLE, "outside"),
    ("click #1", FRAME, None, "no element list"),
    ("click #99", FRAME, TABLE, "no element #99"),
    ("double #99", FRAME, TABLE, "no element #99"),
    ('type #99 "x"', FRAME, TABLE, "no element #99"),
    ("focus #99", FRAME, TABLE, "no element #99"),
    ("scroll #99 0 1", FRAME, TABLE, "no element #99"),
    ("move #99", FRAME, ElementTable(), "no element #99"),
    ("click #3", FRAME, TABLE, "no visible area"),
    ('type #3 "x"', FRAME, TABLE, "no visible area"),
])
def test_unplaceable_targets_raise(line, frame, table, message):
    with pytest.raises(CommandError, match=message):
        plan_events(parse_line(line), frame, table, cursor=(0, 0))


def test_hand_built_commands_without_targets_raise():
    for cmd in (Command("move"), Command("focus"), Command("drag", x=1, y=2), Command("teleport")):
        with pytest.raises(CommandError):
            plan_events(cmd, FRAME, TABLE, cursor=(0, 0))


def test_frame_edges_are_inside():
    assert events("click 0 0")[0].kind == "mouse_move"
    assert events("click 1279 719")[0].kind == "mouse_move"


def test_planning_is_deterministic_and_pure():
    cmd = parse_line("drag 100 100 500 300")
    before = (cmd.x, cmd.y, cmd.x2, cmd.y2)
    assert plan_events(cmd, FRAME, TABLE) == plan_events(cmd, FRAME, TABLE)
    assert (cmd.x, cmd.y, cmd.x2, cmd.y2) == before


def test_every_event_kind_is_in_the_contract():
    allowed = {"mouse_move", "mouse_down", "mouse_up", "scroll", "key_down", "key_up", "text", "sleep"}
    lines = ["click 5 5 x2", "double #1", "drag 1 2 300 400", "scroll 5 5 3 -3", 'type #2 "x"', "press ctrl+a",
             "hold shift", "release mouse", "move 5 5", "wait 10", "focus #1"]
    for line in lines:
        for event in events(line, cursor=(0, 0)):
            assert event.kind in allowed
            if event.kind.startswith("mouse") or event.kind == "scroll":
                assert isinstance(event.x, int) and isinstance(event.y, int)


# --------------------------------------------------------------------------- paste


def test_paste_is_one_event_with_the_whole_text():
    evs = events(r'paste "Name\tAge\nAda\t36"')
    assert evs == [InputEvent("paste", text="Name\tAge\nAda\t36")]
    long = "x" * 1200  # never split: half a block must not be pasted
    assert events(f'paste "{long}"') == [InputEvent("paste", text=long)]


def test_paste_into_an_element_clicks_it_first():
    evs = events('paste #2 "a\tb"')
    assert kinds(no_sleep(evs)) == ["mouse_move", "mouse_down", "mouse_up", "paste"]
    assert (evs[0].x, evs[0].y) == FIELD_CENTRE and evs[-1].text == "a\tb"


def test_type_keeps_tabs_and_newlines_for_the_backend_to_press():
    assert events(r'type "a\tb\nc"') == [InputEvent("text", text="a\tb\nc")]
