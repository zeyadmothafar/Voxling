"""UI Automation backend, against a small window of our own (tests/fixture_app.py).

Nothing here moves the pointer, presses a key or takes focus: the fixture is
shown without activation and is only driven through UI Automation patterns.
Its state file tells the tests what really happened inside it.

Set ``VOXLING_PROBE_WINDOWS=1`` to also time read-only snapshots of a few real
windows on this PC (counts and timings are printed, never names or values).
"""
from __future__ import annotations

import collections
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

from voxling.core.types import ELEMENT_ACTIONS, ROLES, Element, ElementsBackend, ElementTable, Frame
from voxling.win import uia
from voxling.win.uia import UIAElements, clean_name, reading_order, role_for

_windows = pytest.mark.skipif(sys.platform != "win32", reason="UI Automation is Windows only")


def windows_only(test):
    """Live tests: real windows of the fixture app, so they also need a desktop (see conftest)."""
    return pytest.mark.desktop(_windows(test))

FIXTURE = Path(__file__).with_name("fixture_app.py")
TITLE = "Voxling Fixture"
WIN32_TITLE = "Voxling Fixture Win32"
DIALOG_TITLE = "Voxling Fixture Dialog"
SECRET = "S3cr3t-Voxling-Fixture-Pw!"


# --------------------------------------------------------------------------- pure helpers (any OS)


def test_clean_name_collapses_cuts_and_drops_invisible_characters() -> None:
    assert clean_name("  Save \r\n  as… ") == "Save as…"
    assert clean_name("") == ""  # an icon-font glyph is not a name
    assert clean_name("Sen​d﻿") == "Send"
    assert clean_name(None) == ""
    long = clean_name("word " * 60)
    assert len(long) == 80 and long.endswith("…")


def test_roles_are_from_the_shared_vocabulary() -> None:
    for control_type in range(50000, 50041):
        assert role_for(control_type) in ROLES
    assert role_for(50000) == "button" and role_for(50004) == "field" and role_for(50019) == "tab"
    assert role_for(50002) == "checkbox" and role_for(50007) == "row" and role_for(12345) == "group"


def test_reading_order_goes_by_rows_then_left_to_right() -> None:
    rects = {
        "label": (10, 104, 40, 16),  # a short label, a taller field and a button on one line
        "field": (60, 100, 200, 24),
        "go": (270, 98, 60, 28),
        "title": (10, 10, 300, 30),
        "panel": (10, 140, 320, 300),  # a tall panel must not swallow the row beside its middle
        "inside": (20, 280, 80, 20),
        "footer": (10, 460, 100, 20),
    }
    order = reading_order(list(rects), lambda key: rects[key])
    assert order == ["title", "label", "field", "go", "panel", "inside", "footer"]


def test_name_hint_from_automation_id() -> None:
    assert uia._name_from_id("btnCloseWindow") == "btn Close Window"
    assert uia._name_from_id("search_box") == "search box"
    assert uia._name_from_id("1001") == ""
    assert uia._name_from_id("{3f2504e0-4f89-11d3-9a0c-0305e82c3301}") == ""


def test_backend_satisfies_the_protocol_and_constructs_anywhere() -> None:
    backend = UIAElements()  # no COM thread until first use
    assert isinstance(backend, ElementsBackend)
    backend.close()


# --------------------------------------------------------------------------- the fixture window


OPEN_FIXTURES: set[int] = set()  # window handles of running fixtures
TOOK_FOREGROUND: list[int] = []  # fixtures that were in front of the user's windows when checked


def check_foreground() -> None:
    if sys.platform == "win32":
        foreground = uia._w32().foreground()
        if foreground in OPEN_FIXTURES:
            TOOK_FOREGROUND.append(foreground)


class FixtureApp:
    """The fixture process, its window handle and its state file."""

    def __init__(self, folder: Path, *, lifetime: float = 60.0, freeze: float = 2.5, slot: int = 0,
                 win32: bool = False, grid: bool = False) -> None:
        w32 = uia._w32()
        w32.dpi_aware_process()
        width, height = w32._GetSystemMetrics(0), w32._GetSystemMetrics(1)
        # Out of the way: the bottom right corner of the primary display. The window is also
        # almost transparent, off the taskbar and never activated (--ghost).
        x = max(0, width - 400 - 8 * slot)
        y = max(0, height - 680 - 8 * slot)
        self.state_path = folder / ("state-%d-%d.json" % (os.getpid(), time.monotonic_ns()))
        self.process = subprocess.Popen(
            [sys.executable, str(FIXTURE), "--state", str(self.state_path), "--x", str(x), "--y", str(y),
             "--lifetime", str(lifetime), "--freeze", str(freeze), "--ghost"] + (["--win32"] if win32 else [])
            + (["--grid"] if grid else []),
            stdin=subprocess.DEVNULL,
            # The fixture needs a real window. Other test files set QT_QPA_PLATFORM=offscreen
            # for this whole process; it must not reach the fixture.
            env={k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"},
        )
        try:
            self.hwnd = int(self.wait(lambda s: s.get("ready"), 20.0)["hwnd"])
            OPEN_FIXTURES.add(self.hwnd)
            deadline = time.monotonic() + 5.0
            while not w32.is_visible(self.hwnd) and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.15)  # first paint and layout
        except BaseException:
            self.close()
            raise

    def state(self) -> dict[str, Any]:
        for _ in range(60):
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.02)
        return {}

    def wait(self, predicate: Callable[[dict[str, Any]], Any], timeout: float = 4.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            state = self.state()
            if state and predicate(state):
                return state
            if time.monotonic() > deadline:
                raise AssertionError("the fixture never reached the expected state")
            if self.process.poll() is not None:
                raise AssertionError("the fixture exited early")
            time.sleep(0.02)

    def close(self) -> None:
        check_foreground()
        OPEN_FIXTURES.discard(getattr(self, "hwnd", 0))
        try:
            Path(str(self.state_path) + ".quit").write_text("quit", encoding="utf-8")
            try:
                self.process.wait(6.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5.0)
        finally:
            for suffix in ("", ".quit", ".tmp"):
                try:
                    os.remove(str(self.state_path) + suffix)
                except OSError:
                    pass


@pytest.fixture(scope="module")
def ui() -> Iterator[UIAElements]:
    backend = UIAElements()
    yield backend
    backend.close()


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FixtureApp]:
    fixture = FixtureApp(tmp_path_factory.mktemp("fixture"), lifetime=90.0)
    yield fixture
    fixture.close()


@pytest.fixture()
def own_app(tmp_path: Path) -> Iterator[FixtureApp]:
    """A fixture window of its own, for tests that leave it in an odd state."""
    fixture = FixtureApp(tmp_path, lifetime=45.0, slot=1)
    yield fixture
    fixture.close()


@pytest.fixture()
def win32_app(tmp_path: Path) -> Iterator[FixtureApp]:
    """The same form built from classic Win32 controls (the MSAA bridge)."""
    fixture = FixtureApp(tmp_path, lifetime=45.0, slot=2, win32=True)
    yield fixture
    fixture.close()


@pytest.fixture()
def grid_app(tmp_path: Path) -> Iterator[FixtureApp]:
    """A spreadsheet-like window: toolbar buttons and a name box, a 1000-row table, sheet buttons."""
    fixture = FixtureApp(tmp_path, lifetime=45.0, slot=3, grid=True)
    yield fixture
    fixture.close()


@pytest.fixture(autouse=True)
def never_takes_the_foreground() -> Iterator[None]:
    """Nothing in this file may pull a fixture window in front of the person using the PC."""
    yield
    check_foreground()
    taken, TOOK_FOREGROUND[:] = list(TOOK_FOREGROUND), []
    assert not taken, "a fixture window took the foreground"


@pytest.fixture(scope="module")
def frame() -> Frame:
    """A downscaled frame of the primary display, like a real capture."""
    w32 = uia._w32()
    w32.dpi_aware_process()
    width, height = w32._GetSystemMetrics(0), w32._GetSystemMetrics(1)
    scale = 1280 / max(width, 1)
    return Frame(jpeg=b"", width=1280, height=max(1, int(height * scale)), region=(0, 0, width, height), seq=41)


def find(table: ElementTable, role: str, name: str) -> Element:
    for element in table.elements:
        if element.role == role and element.name == name:
            return element
    raise AssertionError("no %s named %r in:\n%s" % (role, name, table.to_prompt()))


def has(table: ElementTable, role: str, name: str) -> bool:
    return any(e.role == role and e.name == name for e in table.elements)


def inside(inner: tuple[int, int, int, int], outer: tuple[int, int, int, int], slack: int = 2) -> bool:
    return (
        inner[0] >= outer[0] - slack
        and inner[1] >= outer[1] - slack
        and inner[0] + inner[2] <= outer[0] + outer[2] + slack
        and inner[1] + inner[3] <= outer[1] + outer[3] + slack
    )


# --------------------------------------------------------------------------- snapshot


@windows_only
def test_snapshot_lists_the_controls_with_roles_actions_and_rects(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    table = ui.snapshot(frame, app.hwnd)
    assert ui.last_error == ""
    assert not table.truncated
    assert table.frame_seq == frame.seq

    window = table.window
    assert window is not None
    assert window.hwnd == app.hwnd and window.pid == app.state()["pid"]
    assert window.title == TITLE
    assert window.app == Path(sys.executable).stem.lower()
    assert window.rect[2] > 100 and window.rect[3] > 100

    assert [e.n for e in table.elements] == list(range(1, len(table.elements) + 1))
    for element in table.elements:
        assert element.role in ROLES
        assert element.actions <= set(ELEMENT_ACTIONS)
        assert inside(element.screen_rect, window.rect), element.to_prompt()
        fx, fy, fw, fh = frame.rect_from_screen(element.screen_rect)
        assert element.rect == (fx, fy, max(1, fw), max(1, fh))
        assert inside(element.rect, (0, 0, frame.width, frame.height))
        assert element.ref is not None and "uia element" in repr(element.ref)

    name = find(table, "field", "Name")
    assert {"set_value", "focus"} <= name.actions and name.enabled and not name.secure
    search = find(table, "button", "Search")
    assert "invoke" in search.actions and search.enabled
    remember = find(table, "checkbox", "Remember me")
    assert "toggle" in remember.actions and remember.value in ("checked", "unchecked")
    colour = find(table, "combobox", "Colour")
    assert "expand" in colour.actions and colour.value in ("Red", "Green", "Blue")
    for item in ("Alpha", "Beta", "Gamma"):
        assert "select" in find(table, "row", item).actions
    assert "invoke" in find(table, "button", "Open dialog").actions
    assert has(table, "text", "Name") and has(table, "text", "Password")
    # A field without an accessible name takes the label beside it.
    assert "set_value" in find(table, "field", "City").actions

    # It reads top to bottom, and a row reads left to right.
    assert name.n < colour.n < search.n < remember.n < find(table, "row", "Alpha").n < find(table, "button", "Freeze").n
    assert find(table, "text", "Name").n == name.n - 1
    # The point a model would click resolves back to the element.
    assert table.at(*search.center) is search
    assert table.at(*name.center) is name
    # The prompt text carries numbers, roles, names and frame rects.
    line = search.to_prompt()
    assert line.startswith("#%d button \"Search\" [" % search.n)


@windows_only
def test_set_value_then_invoke_changes_the_app(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    table = ui.snapshot(frame, app.hwnd)
    clicks = app.state()["search_clicks"]

    result = ui.act(find(table, "field", "Name"), "set_value", "Ada Lovelace")
    assert result.ok and result.via == "uia-value" and result.detail
    assert "Ada" not in result.detail  # what was typed is not echoed
    app.wait(lambda s: s["name"] == "Ada Lovelace")

    result = ui.act(find(table, "button", "Search"), "invoke")
    assert result.ok and result.via == "uia-invoke"
    state = app.wait(lambda s: s["search_clicks"] == clicks + 1)
    assert state["result"] == "Results for Ada Lovelace"

    after = ui.snapshot(frame, app.hwnd)
    assert has(after, "text", "Results for Ada Lovelace")
    assert find(after, "field", "Name").value == "Ada Lovelace"
    assert '= "Ada Lovelace"' in after.to_prompt()


@windows_only
def test_password_field_is_secure_and_its_value_appears_nowhere(
    ui: UIAElements, app: FixtureApp, frame: Frame, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        table = ui.snapshot(frame, app.hwnd)
        password = find(table, "field", "Password")
        focused = ui.focused_element(frame, app.hwnd)
    secret = app.state()["password"]
    assert secret == SECRET
    assert password.secure and password.value is None
    assert "(password)" in password.to_prompt()
    for text in (table.to_prompt(), repr(table), repr(ui.last_stats), ui.last_error, caplog.text, repr(focused)):
        assert secret not in text
    for element in table.elements:
        assert secret not in element.name and secret not in (element.value or "")
        assert secret not in element.automation_id

    # Setting it works (the executor asks the user first), and still nothing is read back.
    with caplog.at_level(logging.DEBUG):
        result = ui.act(password, "set_value", "n3w-Fixture-Pw")
    assert result.ok and result.via == "uia-value"
    assert "n3w-Fixture-Pw" not in result.detail and "n3w-Fixture-Pw" not in caplog.text
    app.wait(lambda s: s["password"] == "n3w-Fixture-Pw")
    again = find(ui.snapshot(frame, app.hwnd), "field", "Password")
    assert again.secure and again.value is None
    assert ui.act(again, "set_value", SECRET).ok
    app.wait(lambda s: s["password"] == SECRET)


@windows_only
def test_toggle_and_select(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    table = ui.snapshot(frame, app.hwnd)
    box = find(table, "checkbox", "Remember me")
    before = app.state()["remember"]
    assert box.value == ("checked" if before else "unchecked")

    result = ui.act(box, "toggle")
    assert result.ok and result.via == "uia-toggle"
    app.wait(lambda s: s["remember"] is (not before))
    assert find(ui.snapshot(frame, app.hwnd), "checkbox", "Remember me").value == (
        "unchecked" if before else "checked"
    )
    # A wanted state: asking for "on" twice leaves it on.
    assert ui.act(box, "toggle", "on").ok
    assert ui.act(box, "toggle", "on").ok
    app.wait(lambda s: s["remember"] is True)
    assert ui.act(box, "toggle", "off").ok
    app.wait(lambda s: s["remember"] is False)

    result = ui.act(find(table, "row", "Beta"), "select")
    assert result.ok and result.via == "uia-select"
    app.wait(lambda s: s["selected"] == "Beta")
    after = ui.snapshot(frame, app.hwnd)
    assert find(after, "row", "Beta").value == "selected"
    assert find(after, "row", "Alpha").value is None
    # "invoke" on a row falls back to selecting it when the app offers nothing else.
    assert ui.act(find(after, "row", "Gamma"), "invoke").ok


@windows_only
def test_disabled_button_is_reported_and_refuses(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    table = ui.snapshot(frame, app.hwnd)
    button = find(table, "button", "Unavailable")
    assert not button.enabled and "(disabled)" in button.to_prompt()
    for action in ("invoke", "focus"):
        result = ui.act(button, action)
        assert not result.ok and result.error == "element_disabled" and "Unavailable" in result.detail
    time.sleep(0.2)
    assert app.state()["disabled_clicks"] == 0
    assert ui.is_current(button)  # unchanged since the snapshot, which is what "current" means


@windows_only
def test_what_cannot_be_done_without_the_pointer_says_needs_drive(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    table = ui.snapshot(frame, app.hwnd)
    result = ui.act(find(table, "button", "Search"), "set_value", "text")
    assert not result.ok and result.error == "needs_drive" and result.detail
    assert "set_value" not in find(table, "button", "Search").actions
    # Qt offers a Value pattern on its combo box and then ignores it: caught by reading back.
    colour = app.state()["colour"]
    result = ui.act(find(table, "combobox", "Colour"), "set_value", "Blue" if colour != "Blue" else "Red")
    assert not result.ok and result.error == "needs_drive"
    assert app.state()["colour"] == colour
    result = ui.act(find(table, "button", "Search"), "toggle")
    assert not result.ok and result.error == "needs_drive"
    assert ui.act(find(table, "button", "Search"), "press").error == "bad_command"
    assert ui.act(Element(n=1, role="button", name="Ghost"), "invoke").error == "stale_element"


@windows_only
def test_combo_box_opens_into_the_next_snapshot(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    table = ui.snapshot(frame, app.hwnd)
    combo = find(table, "combobox", "Colour")
    assert not has(table, "row", "Green")
    result = ui.act(combo, "expand")
    assert result.ok and result.via == "uia-expand"
    try:
        deadline = time.monotonic() + 3.0
        while True:
            opened = ui.snapshot(frame, app.hwnd)
            if has(opened, "row", "Green") or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        for colour in ("Red", "Green", "Blue"):
            assert "select" in find(opened, "row", colour).actions
        assert "expanded" in (find(opened, "combobox", "Colour").value or "")
    finally:
        assert ui.act(combo, "expand", "collapse").ok
    deadline = time.monotonic() + 3.0
    while has(ui.snapshot(frame, app.hwnd), "row", "Green") and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not has(ui.snapshot(frame, app.hwnd), "row", "Green")


@windows_only
def test_limit_keeps_enabled_controls_first(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    full = ui.snapshot(frame, app.hwnd)
    small = ui.snapshot(frame, app.hwnd, limit=6)
    assert len(full.elements) > 6
    assert len(small.elements) == 6 and small.truncated
    assert [e.n for e in small.elements] == [1, 2, 3, 4, 5, 6]
    assert all(e.enabled and e.role != "text" for e in small.elements)
    assert "(more elements not listed)" in small.to_prompt()
    tops = [e.screen_rect[1] for e in small.elements]
    assert tops == sorted(tops) or len(set(tops)) < len(tops)  # still in reading order


@windows_only
def test_elements_outside_the_frame_are_dropped_and_partly_visible_ones_clipped(
    ui: UIAElements, app: FixtureApp, frame: Frame
) -> None:
    table = ui.snapshot(frame, app.hwnd)
    search = find(table, "button", "Search")
    x, y, w, h = search.screen_rect
    # A frame that ends halfway through the Search button.
    cut = Frame(jpeg=b"", width=640, height=360, region=(x - 200, y - 300, 200 + w // 2, 300 + h // 2), seq=3)
    clipped = ui.snapshot(cut, app.hwnd)
    part = find(clipped, "button", "Search")
    assert part.screen_rect[2] <= w // 2 + 1 and part.screen_rect[3] <= h // 2 + 1
    assert inside(part.rect, (0, 0, cut.width, cut.height))
    assert not has(clipped, "button", "Open dialog")  # below the frame
    # A frame of some other part of the screen shows nothing of this window.
    elsewhere = Frame(jpeg=b"", width=100, height=100, region=(x - 5000, y - 5000, 100, 100), seq=4)
    assert ui.snapshot(elsewhere, app.hwnd).elements == []


@windows_only
def test_windows_that_cannot_be_read_give_an_empty_table_and_a_reason(ui: UIAElements, frame: Frame) -> None:
    table = ui.snapshot(frame, 0x7FFF0001)  # no such window
    assert table.elements == [] and table.frame_seq == frame.seq
    assert ui.last_error
    assert table.to_prompt() == "(no accessible elements)"


@windows_only
def test_is_current_and_focused_element_on_a_window_without_focus(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    table = ui.snapshot(frame, app.hwnd)
    assert all(ui.is_current(e) for e in table.elements)
    assert not ui.is_current(Element(n=1, role="button", name="Ghost"))
    # The fixture never takes focus, so whatever has focus is not inside it.
    assert ui.focused_element(frame, app.hwnd) is None


@windows_only
def test_a_second_thread_can_snapshot_at_the_same_time(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    results: list[int] = []
    errors: list[BaseException] = []
    start = threading.Barrier(3)

    def work() -> None:
        try:
            start.wait(5.0)
            for _ in range(4):
                table = ui.snapshot(frame, app.hwnd)
                find(table, "button", "Search")
                assert ui.is_current(find(table, "field", "Name"))
                results.append(len(table.elements))
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30.0)
    assert not errors, errors
    assert len(results) == 12 and len(set(results)) == 1


# --------------------------------------------------------------------------- dialogs, busy and hung apps


@windows_only
def test_invoking_a_button_that_opens_a_modal_dialog_returns(ui: UIAElements, own_app: FixtureApp, frame: Frame) -> None:
    app = own_app
    table = ui.snapshot(frame, app.hwnd)
    started = time.monotonic()
    result = ui.act(find(table, "button", "Open dialog"), "invoke")
    assert time.monotonic() - started < 2.5
    assert result.ok and result.via == "uia-invoke"
    app.wait(lambda s: s["dialog_open"])

    # The dialog belongs to the window, so it is in the window's next snapshot, first.
    deadline = time.monotonic() + 3.0
    while True:
        with_dialog = ui.snapshot(frame, app.hwnd)
        if has(with_dialog, "button", "Close dialog") or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert with_dialog.elements[0].role == "window" and with_dialog.elements[0].name == DIALOG_TITLE
    close = find(with_dialog, "button", "Close dialog")
    assert close.enabled and close.n < find(with_dialog, "field", "Name").n
    # The window behind a modal dialog is blocked, and says so.
    blocked = find(with_dialog, "field", "Name")
    assert not blocked.enabled
    refused = ui.act(blocked, "set_value", "x")
    assert not refused.ok and refused.error == "element_disabled"

    assert ui.act(close, "invoke").ok
    app.wait(lambda s: not s["dialog_open"] and s["dialogs_closed"] == 1)
    deadline = time.monotonic() + 3.0
    while True:
        after = ui.snapshot(frame, app.hwnd)
        if (has(after, "field", "Name") and find(after, "field", "Name").enabled) or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert find(after, "field", "Name").enabled and not has(after, "button", "Close dialog"), ui.last_error
    assert not ui.is_current(close)  # the dialog is gone


@windows_only
def test_an_action_whose_handler_blocks_is_reported_as_busy_not_as_a_hang(
    ui: UIAElements, own_app: FixtureApp, frame: Frame
) -> None:
    """Qt runs Toggle inside the call; this handler opens a modal dialog and so never returns."""
    app = own_app
    table = ui.snapshot(frame, app.hwnd)
    started = time.monotonic()
    result = ui.act(find(table, "checkbox", "Ask first"), "toggle")
    elapsed = time.monotonic() - started
    assert elapsed < 2.5, elapsed
    assert result.ok and result.via == "uia-toggle" and "busy" in result.detail
    app.wait(lambda s: s["dialog_open"] and s["ask"])

    # While the app sits in that handler UI Automation cannot reach it at all. That must be
    # quick and clear, not a frozen agent.
    started = time.monotonic()
    during = ui.snapshot(frame, app.hwnd)
    assert time.monotonic() - started < 1.5
    assert during.elements == [] and "busy" in ui.last_error
    started = time.monotonic()
    refused = ui.act(find(table, "button", "Search"), "invoke")
    assert time.monotonic() - started < 1.5
    assert not refused.ok and refused.error == "needs_drive"
    assert not ui.is_current(find(table, "button", "Search"))


@windows_only
def test_a_hung_app_gives_a_clear_error_and_recovers(ui: UIAElements, own_app: FixtureApp, frame: Frame) -> None:
    app = own_app
    table = ui.snapshot(frame, app.hwnd)
    search = find(table, "button", "Search")
    assert ui.is_current(search)
    assert ui.act(find(table, "button", "Freeze"), "invoke").ok  # sleeps 2.5 s on its UI thread
    app.wait(lambda s: s["freezes"] == 1)
    time.sleep(0.1)

    started = time.monotonic()
    frozen = ui.snapshot(frame, app.hwnd)
    assert time.monotonic() - started < 1.5
    assert frozen.elements == [] and "not responding" in ui.last_error
    assert frozen.window is not None and frozen.window.title == TITLE
    started = time.monotonic()
    result = ui.act(search, "invoke")
    assert time.monotonic() - started < 1.5
    assert not result.ok and result.error == "failed" and "not responding" in result.detail
    assert not ui.is_current(search)

    deadline = time.monotonic() + 8.0
    while True:
        thawed = ui.snapshot(frame, app.hwnd)
        if thawed.elements or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    assert has(thawed, "button", "Search") and ui.last_error == ""
    assert ui.is_current(find(thawed, "button", "Search"))


@windows_only
def test_is_current_notices_a_moved_window_and_a_closed_one(ui: UIAElements, own_app: FixtureApp, frame: Frame) -> None:
    import ctypes

    app = own_app
    table = ui.snapshot(frame, app.hwnd)
    search = find(table, "button", "Search")
    assert ui.is_current(search)

    x, y, _w, _h = table.window.rect
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_int
    assert user32.SetWindowPos(app.hwnd, None, x - 60, y - 40, 0, 0, 0x0001 | 0x0004 | 0x0010)  # no size, z, activate
    deadline = time.monotonic() + 3.0
    while ui.is_current(search) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not ui.is_current(search)  # same control, but not where the screenshot shows it
    moved = find(ui.snapshot(frame, app.hwnd), "button", "Search")
    assert ui.is_current(moved) and moved.screen_rect[0] < search.screen_rect[0]

    app.close()
    assert not ui.is_current(moved)
    result = ui.act(moved, "invoke")
    assert not result.ok and result.error == "stale_element"
    gone = ui.snapshot(frame, app.hwnd)
    assert gone.elements == [] and ui.last_error


# --------------------------------------------------------------------------- classic Win32 controls


@windows_only
def test_classic_win32_controls_through_the_msaa_bridge(ui: UIAElements, win32_app: FixtureApp, frame: Frame) -> None:
    app = win32_app
    table = ui.snapshot(frame, app.hwnd)
    assert table.window is not None and table.window.title == WIN32_TITLE
    name = find(table, "field", "Name")  # named by the static text before it; the colon is dropped
    password = find(table, "field", "Password")
    assert password.secure and password.value is None
    assert SECRET not in table.to_prompt() and SECRET not in repr(table)
    assert find(table, "combobox", "Colour").value == "Red"
    assert find(table, "checkbox", "Remember me").value == "unchecked"
    assert not find(table, "button", "Unavailable").enabled
    for element in table.elements:
        assert inside(element.screen_rect, table.window.rect), element.to_prompt()

    assert ui.act(name, "set_value", "Grace").ok
    app.wait(lambda s: s["name"] == "Grace")
    assert ui.act(find(table, "button", "Search"), "invoke").ok
    app.wait(lambda s: s["search_clicks"] == 1 and s["result"] == "Results for Grace")
    assert ui.act(find(table, "checkbox", "Remember me"), "toggle").ok
    app.wait(lambda s: s["remember"] is True)
    assert ui.act(find(table, "button", "Unavailable"), "invoke").error == "element_disabled"

    # A classic list box changes its selection silently when asked through UI Automation;
    # the backend posts the notification a click would have sent, so the app hears of it.
    result = ui.act(find(table, "row", "Beta"), "invoke")  # a click on a classic row selects it
    assert result.ok and result.via == "uia-select"
    app.wait(lambda s: s["selected"] == "Beta")
    # Opening one would take the double-click Windows synthesizes for these rows: not in the background.
    refused = ui.act(find(table, "row", "Beta"), "invoke", "open")
    assert not refused.ok and refused.error == "needs_drive"
    assert ui.act(find(table, "row", "Gamma"), "select").ok
    app.wait(lambda s: s["selected"] == "Gamma")

    # Choosing from a classic combo box: open it, pick the row. The list closes and the app hears of it.
    assert ui.act(find(table, "combobox", "Colour"), "expand").ok
    deadline = time.monotonic() + 3.0
    while True:
        opened = ui.snapshot(frame, app.hwnd)
        if has(opened, "row", "Green") or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert not has(opened, "button", "Close") or find(opened, "button", "Close").screen_rect[1] < name.screen_rect[1]
    result = ui.act(find(opened, "row", "Green"), "invoke")
    assert result.ok and result.via == "uia-select"
    app.wait(lambda s: s["colour"] == "Green")
    deadline = time.monotonic() + 3.0
    while True:
        closed = ui.snapshot(frame, app.hwnd)
        if not has(closed, "row", "Green") or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert not has(closed, "row", "Green") and find(closed, "combobox", "Colour").value == "Green"
    # Or in one step, by value.
    assert ui.act(find(closed, "combobox", "Colour"), "set_value", "Blue").ok
    app.wait(lambda s: s["colour"] == "Blue")

    after = ui.snapshot(frame, app.hwnd)
    assert find(after, "field", "Name").value == "Grace"
    assert has(after, "text", "Results for Grace")
    assert find(after, "row", "Gamma").value == "selected"
    assert find(after, "checkbox", "Remember me").value == "checked"


@windows_only
def test_scrolling_a_list_without_the_wheel(ui: UIAElements, win32_app: FixtureApp, frame: Frame) -> None:
    app = win32_app
    table = ui.snapshot(frame, app.hwnd)
    lists = [e for e in table.elements if e.role == "list" and "scroll" in e.actions]
    assert len(lists) == 1  # the list box holds more rows than fit, so it is listed as something to scroll
    box = lists[0]
    assert has(table, "row", "Alpha") and not has(table, "row", "Kappa")  # rows out of view are not listed
    assert app.state()["top_index"] == 0

    result = ui.act(box, "scroll", "down")  # one page
    assert result.ok and result.via == "uia-scroll"
    page = app.wait(lambda s: s["top_index"] > 0)["top_index"]
    assert ui.act(box, "scroll", "down 1").ok  # one wheel notch
    notch = app.wait(lambda s: s["top_index"] > page)["top_index"]
    assert ui.act(box, "scroll", "bottom").ok
    bottom = app.wait(lambda s: s["top_index"] > notch)["top_index"]
    scrolled = ui.snapshot(frame, app.hwnd)
    assert has(scrolled, "row", "Mu") and not has(scrolled, "row", "Alpha")
    # Scrolling "at" a row scrolls the list it is in.
    assert ui.act(find(scrolled, "row", "Mu"), "scroll", "up").ok
    app.wait(lambda s: s["top_index"] < bottom)
    assert ui.act(box, "scroll", "top").ok
    app.wait(lambda s: s["top_index"] == 0)
    # Nothing to scroll around a button: that takes the real wheel.
    refused = ui.act(find(table, "button", "Search"), "scroll", "down")
    assert not refused.ok and refused.error == "needs_drive"


@windows_only
def test_a_big_grid_lists_a_few_cells_and_leaves_room_for_the_rest_of_the_window(
    ui: UIAElements, grid_app: FixtureApp, frame: Frame
) -> None:
    """A spreadsheet's cells must not crowd out its toolbar, name box and sheet tabs."""
    table = ui.snapshot(frame, grid_app.hwnd, limit=24)
    assert ui.last_error == ""
    grid = find(table, "list", "Sheet")
    assert grid.value is not None and grid.value.startswith("table, 1000 rows, 6 columns")
    assert "more not listed" in grid.value
    cells = [e for e in table.elements if e.role == "row"]
    assert uia.GRID_ITEMS <= len(cells) <= uia.GRID_ITEMS + 1  # a handful, plus the current cell
    current = find(table, "row", "r5c2")  # beyond the first few, but it has the focus
    assert current.focused and current.value == "selected"
    for role, name in (("button", "Bold"), ("button", "Italic"), ("field", "Name Box"),
                       ("button", "Sheet1"), ("button", "Sheet2")):
        assert has(table, role, name), (role, name)
    assert not table.truncated
    assert ui.last_stats["calls"] < 60  # the cells left out are not entered either


@windows_only
def test_classic_win32_modal_dialog_opened_from_the_click_handler(
    ui: UIAElements, win32_app: FixtureApp, frame: Frame
) -> None:
    """This button runs a modal message loop inside its click handler, the classic way."""
    app = win32_app
    table = ui.snapshot(frame, app.hwnd)
    started = time.monotonic()
    result = ui.act(find(table, "button", "Open dialog"), "invoke")
    assert time.monotonic() - started < 2.5
    assert result.ok and result.via == "uia-invoke"
    app.wait(lambda s: s["dialog_open"])

    deadline = time.monotonic() + 3.0
    while True:
        with_dialog = ui.snapshot(frame, app.hwnd)
        if has(with_dialog, "button", "Close dialog") or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert with_dialog.elements[0].role == "window" and with_dialog.elements[0].name == DIALOG_TITLE
    assert not find(with_dialog, "field", "Name").enabled  # the owner is blocked
    assert ui.act(find(with_dialog, "button", "Close dialog"), "invoke").ok
    app.wait(lambda s: not s["dialog_open"] and s["dialogs_closed"] == 1)
    deadline = time.monotonic() + 3.0
    while True:
        after = ui.snapshot(frame, app.hwnd)
        if (has(after, "field", "Name") and find(after, "field", "Name").enabled) or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert find(after, "field", "Name").enabled


# --------------------------------------------------------------------------- the COM thread


@windows_only
def test_a_stuck_call_times_out_and_the_backend_keeps_working(app: FixtureApp, frame: Frame) -> None:
    backend = UIAElements()
    try:
        assert has(backend.snapshot(frame, app.hwnd), "button", "Search")
        started = time.monotonic()
        with pytest.raises(uia.UIAError):
            backend._submit(lambda ctx: time.sleep(3.0), 0.2)  # a provider that never answers
        assert time.monotonic() - started < 1.5
        # A fresh thread has taken over; the stuck one finishes on its own.
        started = time.monotonic()
        assert has(backend.snapshot(frame, app.hwnd), "button", "Search")
        assert time.monotonic() - started < 2.5  # well before the stuck call comes back

        kind, _payload = backend._bounded(lambda: time.sleep(1.0), 0.1)
        assert kind == "timeout"
        result = backend._finish(("timeout", None), "uia-invoke", "Pressed it.", "it")
        assert result.ok and result.via == "uia-invoke" and "busy" in result.detail
    finally:
        backend.close()
    after = backend.snapshot(frame, app.hwnd)
    assert after.elements == [] and backend.last_error
    assert backend.act(Element(n=1, role="button"), "invoke").error == "stale_element"


@windows_only
def test_a_chromium_window_that_has_not_built_its_tree_yet_is_given_a_moment(
    app: FixtureApp, frame: Frame, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first walk of a browser window finds no page content; the snapshot waits and walks again.

    No browser is started for this: the thin first walk is simulated on the fixture window.
    """
    backend = UIAElements()
    try:
        real_walk = backend._walk_all
        walks: list[int] = []

        def thin_then_real(ctx: Any, hwnd: int, frame_: Any, deadline: float) -> Any:
            state, popups, problem = real_walk(ctx, hwnd, frame_, deadline)
            walks.append(len(state.cands))
            if len(walks) == 1:
                thin = uia._WalkState(deadline)
                thin.cands = state.cands[:2]
                thin.nodes = 2
                return thin, popups, problem
            state.live_docs = 1  # the page is there now
            return state, popups, problem

        monkeypatch.setattr(backend, "_walk_all", thin_then_real)
        monkeypatch.setattr(uia._w32(), "child_with_class", lambda hwnd, cls, **_kw: app.hwnd)
        table = backend.snapshot(frame, app.hwnd)
        assert len(walks) == 2 and backend.last_stats["warmed"] is True
        assert has(table, "button", "Search")
        # Asked again straight away, it does not wait a second time.
        walks.clear()
        monkeypatch.setattr(backend, "_walk_all", real_walk)
        backend.snapshot(frame, app.hwnd)
        assert backend.last_stats["warmed"] is False
    finally:
        backend.close()


# --------------------------------------------------------------------------- timings


@windows_only
def test_snapshot_timings(ui: UIAElements, app: FixtureApp, frame: Frame) -> None:
    times = []
    for _ in range(12):
        started = time.perf_counter()
        table = ui.snapshot(frame, app.hwnd)
        times.append((time.perf_counter() - started) * 1000.0)
    times.sort()
    median = times[len(times) // 2]
    stats = dict(ui.last_stats)
    print("\n[uia timing] fixture: median %.1f ms, max %.1f ms, %d elements, %s nodes, %s calls" % (
        median, times[-1], len(table.elements), stats.get("nodes"), stats.get("calls")))
    assert median < 300.0

    if os.environ.get("VOXLING_PROBE_WINDOWS") != "1":
        return
    # Read-only, and only counts and timings are printed: never a name or a value.
    w32 = uia._w32()
    seen: set[str] = set()
    candidates: list[int] = []

    def visit(top: int, _lparam: int) -> bool:
        top = int(top)
        if top != app.hwnd and w32.is_visible(top) and not w32.is_iconic(top) and not w32.is_cloaked(top):
            if w32.title(top) and w32.pid(top) != os.getpid():
                kind = "%s/%s" % (w32.exe_name(w32.pid(top)), w32.class_name(top))
                if kind not in seen and w32.rect(top)[2] > 300:
                    seen.add(kind)
                    candidates.append(top)
        return len(candidates) < 6

    w32._EnumWindows(w32.EnumProc(visit), 0)
    for hwnd in candidates:
        runs = []
        for _ in range(3):
            started = time.perf_counter()
            real = ui.snapshot(None, hwnd)
            runs.append(round((time.perf_counter() - started) * 1000.0))
            stats = dict(ui.last_stats)
        roles = collections.Counter(e.role for e in real.elements)
        print("[uia timing] %s [%s]: runs %s ms, %d elements, %s nodes, %s calls, truncated=%s, roles=%s, error=%r" % (
            w32.exe_name(w32.pid(hwnd)), w32.class_name(hwnd), runs, len(real.elements), stats.get("nodes"),
            stats.get("calls"), real.truncated, dict(roles), ui.last_error))
        assert max(runs) < 5000
        assert all(e.value is None for e in real.elements if e.secure)


class _FakeFn:
    """A ctypes function stand-in: takes restype/argtypes, answers with ``result``."""

    def __init__(self, name, result=0):
        self.name, self.result, self.calls = name, result, []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


class _User32Of32BitPython:
    """user32 as 32-bit Python sees it: no GetWindowLongPtrW export, only GetWindowLongW."""

    def __init__(self):
        self.fns = {"GetWindowLongW": _FakeFn("GetWindowLongW", 0x00C00000)}

    def __getattr__(self, name):
        if name.startswith("__") or name == "GetWindowLongPtrW":
            raise AttributeError(name)
        return self.fns.setdefault(name, _FakeFn(name))


def test_win32_helpers_work_without_the_ptr_export_on_32_bit_python(monkeypatch):
    import ctypes as real_ctypes

    from voxling.win import uia as uia_module

    user32 = _User32Of32BitPython()

    def windll(name, use_last_error=False):
        if name == "user32":
            return user32
        if name == "kernel32":
            return type("K", (), {"__getattr__": lambda self, n: _FakeFn(n)})()
        raise OSError(name)  # dwmapi: not there

    monkeypatch.setattr(real_ctypes, "WinDLL", windll)
    w = uia_module._Win32()
    assert w.has_caption(1234), "GetWindowLongW answers when GetWindowLongPtrW does not exist"
    assert user32.fns["GetWindowLongW"].calls == [(1234, -16)]


@windows_only
def test_a_press_by_one_named_pattern_goes_to_that_pattern_and_to_no_other(
    ui: UIAElements, own_app: FixtureApp, frame: Frame
) -> None:
    table = ui.snapshot(frame, own_app.hwnd)
    search = find(table, "button", "Search")
    clicks = own_app.state()["search_clicks"]
    facts = ui.facts(search)
    assert "Invoke" in facts["patterns"] and facts["enabled"] is True and facts["width"] > 0 and facts["height"] > 0
    assert isinstance(facts["control_type"], int) and "Search" not in repr(facts)  # what it is, never what it says

    result = ui.press_by(search, "Invoke")
    assert result.ok and result.via == "uia-invoke" and ui.used(search) == "Invoke" and ui.last_hresult == 0
    own_app.wait(lambda s: s["search_clicks"] == clicks + 1)

    # A pattern the control does not offer: it is not pressed some other way instead.
    refused = ui.press_by(search, "Toggle")
    assert not refused.ok and refused.error
    assert ui.press_by(search, "Click").error == "bad_command"
    assert ui.press_by(Element(n=1, role="button", name="Ghost"), "Invoke").error == "stale_element"
    time.sleep(0.4)
    assert own_app.state()["search_clicks"] == clicks + 1

    box = find(table, "checkbox", "Remember me")
    was = ui.states(box).get("toggle")
    assert was in ("on", "off") and "Toggle" in ui.facts(box)["patterns"]
    assert ui.press_by(box, "Toggle").ok and ui.used(box) == "Toggle"
    deadline = time.monotonic() + 3.0
    while ui.states(box).get("toggle") == was and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ui.states(box).get("toggle") == ("off" if was == "on" else "on")
    assert ui.press_by(box, "Toggle", was).ok  # ... and back to the state that is asked for

    # A window that is not a web page marks no page: where its things stand "cannot be told", which is not "nowhere".
    assert ui.parts_of([search, box]) == [None, None]
    ghost = Element(n=1, role="button", name="Ghost")
    assert ui.states(ghost) == {} and ui.facts(ghost) == {} and ui.used(ghost) == "" and ui.parts_of([ghost]) == [None]
