"""Giving the mouse back (win.handback): bursts, the pointer and the window put back, pause on the user's own
touch, "continue", the marker, the settings, and UI Automation before the real pointer.

Everything here runs on fakes: ``SendInput``, the pointer position, the window in front and the hooks. Nothing
moves the real mouse or touches a window, except the one opt-in test at the end
(``VOXLING_REAL_INPUT_TESTS=1``), which moves the pointer over a window it creates itself.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from types import SimpleNamespace

import pytest

from voxling.core.config import Settings
from voxling.core.types import ActionResult, Element, InputEvent
from voxling.win import handback
from voxling.win.handback import PointerKeeper, is_resume, keeps_front, keeper_of
from tests.test_brain_loop import FakeInput, make, run


# --------------------------------------------------------------------------- fakes


class ManualTimer:
    """Stands in for threading.Timer: the test fires it."""

    def __init__(self, delay, fn):
        self.delay, self.fn, self.cancelled = delay, fn, False

    def cancel(self):
        self.cancelled = True


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Inner:
    """A fake SendInput backend: records events, moves the fake pointer on absolute moves, holds buttons."""

    name = "fake"

    def __init__(self, desk):
        self.desk = desk
        self.events: list[InputEvent] = []
        self.released = 0
        self.buttons: set[str] = set()
        self.keys: set[str] = set()

    def post(self, events):
        for ev in events:
            self.events.append(ev)
            if ev.x is not None and ev.y is not None and not self.desk.drift:
                self.desk.pointer = (ev.x, ev.y)
            if ev.kind == "mouse_down":
                self.buttons.add(ev.button)
            elif ev.kind == "mouse_up":
                self.buttons.discard(ev.button)
            elif ev.kind == "key_down":
                self.keys.add(ev.key)
            elif ev.kind == "key_up":
                self.keys.discard(ev.key)

    def held(self):
        return tuple(self.keys), tuple(self.buttons)

    def release_all(self):
        self.released += 1
        self.buttons.clear()
        self.keys.clear()


class Desk:
    """The fake desktop: where the pointer is and which window is in front."""

    def __init__(self):
        self.pointer = (640, 400)
        self.front = 555  # the user's own window
        self.focus = 5551
        self.drift = False  # a tagged move that lands somewhere else (so SetCursorPos must fix it)
        self.set_cursor_calls: list[tuple[int, int]] = []
        self.activated: list[int] = []
        self.usable = {555: True}

    def set_cursor(self, x, y):
        self.set_cursor_calls.append((x, y))
        self.pointer = (x, y)
        return True

    def activate(self, hwnd):
        self.activated.append(hwnd)
        self.front = hwnd
        return True


def keeper(desk=None, **settings):
    desk = desk or Desk()
    s = Settings()
    for k, v in settings.items():
        setattr(s, k, v)
    timers: list[ManualTimer] = []

    def timer(delay, fn):
        t = ManualTimer(delay, fn)
        timers.append(t)
        return t

    marks: list[bool] = []
    monitor = SimpleNamespace(noted=[], note_pointer=lambda x, y: monitor.noted.append((x, y)))
    clock = Clock()
    k = PointerKeeper(Inner(desk), settings=s, monitor=monitor, activate=desk.activate, on_marker=marks.append,
                      cursor=lambda: desk.pointer, set_cursor=desk.set_cursor, front=lambda: desk.front,
                      focused=lambda: desk.focus, usable=lambda h: desk.usable.get(h, False), clock=clock,
                      timer=timer)
    return SimpleNamespace(k=k, desk=desk, timers=timers, marks=marks, monitor=monitor, clock=clock, s=s)


def fire(env):
    """The idle timer goes off (time has passed)."""
    live = [t for t in env.timers if not t.cancelled]
    assert live, "no hand-back was scheduled"
    env.clock.t += env.k.idle_s + 0.1
    live[-1].cancelled = True
    live[-1].fn()


def click(x, y):
    return [InputEvent("mouse_move", x=x, y=y), InputEvent("mouse_down", x=x, y=y), InputEvent("mouse_up", x=x, y=y)]


def step(env, events, *, activate=0, keep=False):
    """One executor step: begin, (bring a window forward), post, end."""
    seq = env.k.begin_step(keep_front=keep)
    if activate:
        env.desk.activate(activate)
        env.k.note_front(activate)
    env.k.post(events)
    env.k.end_step()
    return seq


# --------------------------------------------------------------------------- the pointer goes back


def test_the_pointer_goes_back_exactly_where_it_was_after_the_burst():
    env = keeper()
    step(env, click(100, 120))
    assert env.desk.pointer == (100, 120)
    assert env.k.handbacks == 0  # not between steps: only when the burst is over
    fire(env)
    assert env.desk.pointer == (640, 400)
    last = env.k.inner.events[-1]
    assert (last.kind, last.x, last.y) == ("mouse_move", 640, 400)  # a tagged move through SendInput
    assert env.desk.set_cursor_calls == []  # it landed on its pixel: no correction needed
    assert env.monitor.noted[-1] == (640, 400)  # the hooks know the move back is Voxling's
    assert env.k.handbacks == 1


def test_a_move_back_that_lands_off_is_corrected_with_setcursorpos():
    env = keeper()
    step(env, click(100, 120))
    env.desk.drift = True  # the tagged move is ignored (another DPI, a pointer speed quirk)
    fire(env)
    assert env.desk.set_cursor_calls == [(640, 400)]
    assert env.desk.pointer == (640, 400)


def test_back_to_back_steps_are_one_burst_and_the_pointer_is_taken_once():
    env = keeper()
    step(env, click(100, 120))
    env.clock.t += 0.3
    step(env, click(300, 200))  # comes before the idle timer: the same burst
    env.clock.t += 0.3
    step(env, [InputEvent("scroll", x=300, y=200, dy=3)])
    assert env.k.handbacks == 0
    assert sum(1 for t in env.timers if not t.cancelled) == 1
    fire(env)
    assert env.k.handbacks == 1
    assert env.desk.pointer == (640, 400)  # the place from before the FIRST step, not from between steps


def test_never_handed_back_in_the_middle_of_a_drag():
    env = keeper()
    step(env, [InputEvent("mouse_move", x=10, y=10), InputEvent("mouse_down", x=10, y=10)])
    fire(env)
    assert env.k.handbacks == 0 and env.desk.pointer == (10, 10)  # the button is still down
    step(env, [InputEvent("mouse_move", x=90, y=10), InputEvent("mouse_up", x=90, y=10)])
    fire(env)
    assert env.k.handbacks == 1 and env.desk.pointer == (640, 400)


def test_keys_only_move_no_pointer_and_show_no_marker():
    env = keeper()
    step(env, [InputEvent("key_down", key="ctrl"), InputEvent("key_up", key="ctrl")])
    fire(env)
    assert not any(e.kind == "mouse_move" for e in env.k.inner.events)
    assert env.marks == []


def test_the_task_ending_hands_back_at_once():
    env = keeper()
    step(env, click(100, 120))
    assert env.k.end_burst() is True
    assert env.desk.pointer == (640, 400)
    assert all(t.cancelled for t in env.timers)


def test_handback_off_leaves_the_pointer_where_voxling_left_it():
    env = keeper(mouse_handback=False)
    step(env, click(100, 120), activate=100)
    fire(env)
    assert env.desk.pointer == (100, 120)
    assert env.desk.activated == [100]  # no window put back either
    assert env.marks == [True, False]  # the marker still goes when Voxling lets go


# --------------------------------------------------------------------------- the window in front comes back


def test_the_users_window_comes_back_to_the_front_when_voxling_moved_it():
    env = keeper()
    step(env, click(100, 120), activate=100)
    fire(env)
    assert env.desk.activated == [100, 555]
    assert env.desk.front == 555


def test_the_window_stays_when_the_user_asked_to_see_it():
    assert keeps_front("open Spotify and press play")
    assert keeps_front("show me the settings") and keeps_front("افتح الإعدادات") and keeps_front("muéstrame la hoja")
    assert not keeps_front("in Spotify press next")
    env = keeper()
    step(env, click(100, 120), activate=100, keep=True)
    fire(env)
    assert env.desk.activated == [100] and env.desk.front == 100


def test_the_window_stays_when_something_new_came_in_front():
    env = keeper()
    step(env, click(100, 120), activate=100)
    env.desk.front = 777  # the click opened a dialog
    fire(env)
    assert env.desk.activated == [100] and env.desk.front == 777


def test_the_window_stays_when_the_users_window_is_gone_or_voxlings_own():
    env = keeper()
    env.desk.usable[555] = False
    step(env, click(100, 120), activate=100)
    fire(env)
    assert env.desk.activated == [100]


def test_nothing_is_brought_forward_when_voxling_never_moved_the_front():
    env = keeper()
    env.desk.front = 100  # the user was already in the target window
    step(env, click(100, 120))
    fire(env)
    assert env.desk.activated == []


def test_esc_twice_puts_the_pointer_back_but_not_the_window():
    env = keeper()
    step(env, click(100, 120), activate=100)
    env.k.reset()
    assert env.desk.pointer == (640, 400) and env.desk.front == 100


# --------------------------------------------------------------------------- pause on the user's own touch


def test_real_input_during_a_burst_pauses_it_and_lets_go():
    env = keeper()
    seq = env.k.begin_step()
    env.k.post([InputEvent("mouse_move", x=10, y=10), InputEvent("mouse_down", x=10, y=10)])
    env.desk.pointer = (700, 700)  # the user grabbed the mouse
    assert env.k.user_input("mouse_move") is True
    assert env.k.paused and env.k.pause_kind == "mouse"
    assert env.k.interrupted(seq)
    assert env.k.inner.released == 1 and env.k.inner.buttons == set()  # the held button was let go
    assert env.marks == [True, False]
    assert env.k.user_input("mouse_move") is False  # said once: more moving is not a second pause
    env.k.end_step()
    assert not [t for t in env.timers if not t.cancelled]
    assert env.desk.pointer == (700, 700)  # the pointer stays with the user: never snapped back


def test_keyboard_use_says_keyboard():
    env = keeper()
    env.k.begin_step()
    env.k.post([InputEvent("key_down", key="a"), InputEvent("key_up", key="a")])
    assert env.k.user_input("key") is True and env.k.pause_kind == "keys"


def test_input_between_bursts_pauses_nothing():
    env = keeper()
    assert env.k.user_input("mouse_move") is False  # nothing held
    step(env, click(100, 120))
    fire(env)
    assert env.k.user_input("mouse_button") is False  # handed back already
    assert not env.k.paused


def test_pause_off_keeps_going_unless_allow_everything_is_on():
    env = keeper(pause_on_touch=False)
    env.k.begin_step()
    env.k.post(click(1, 1))
    assert env.k.user_input("mouse_move") is False and not env.k.paused
    env.s.allow_all = "session"
    assert env.k.pause_on()  # with Allow everything on, the user's touch is always the brake
    assert env.k.user_input("mouse_move") is True


def test_voxlings_own_injected_input_never_pauses():
    """Tagged events (Voxling's own SendInput) never reach on_user_input; the user's own do."""
    from voxling.win.hooks import HookCore

    env = keeper()
    env.k.begin_step()
    env.k.post(click(100, 100))
    core = HookCore(None, None, pointer_tolerance_px=6)

    def feed(actions):
        for a in actions:
            if a.startswith("user:"):
                env.k.user_input(a[5:])

    t = time.monotonic()
    feed(core.mouse_event("move", 100, 100, True, t))
    feed(core.mouse_event("move", 400, 300, True, t + 0.01))  # Voxling's own move, far away
    feed(core.mouse_event("button", 400, 300, True, t + 0.02))
    swallow, actions = core.key_event(0x41, True, True, t + 0.03)
    feed(actions)
    assert not env.k.paused
    feed(core.mouse_event("move", 460, 330, False, t + 0.5))  # the user's hand
    assert env.k.paused


def test_a_step_waits_for_continue_and_goes_on():
    env = keeper()
    env.k.begin_step()
    env.k.post(click(1, 1))
    env.k.user_input("wheel")

    async def main():
        waiting = asyncio.ensure_future(env.k.wait_ready())
        await asyncio.sleep(0.12)
        assert not waiting.done()  # nothing goes on until the user's word
        assert env.k.resume() is True
        return await asyncio.wait_for(waiting, 1)

    assert run(main()) == "go"
    assert not env.k.paused


def test_asking_for_something_else_ends_the_paused_work():
    env = keeper()
    env.k.begin_step()
    env.k.post(click(1, 1))
    env.k.user_input("wheel")

    async def main():
        waiting = asyncio.ensure_future(env.k.wait_ready())
        await asyncio.sleep(0.06)
        env.k.abandon()
        return await asyncio.wait_for(waiting, 1)

    assert run(main()) == "abandoned"


def test_continue_in_every_language_voxling_speaks():
    for said in ("continue", "Continue.", "ok, go on", "carry on please", "keep going", "you can continue",
                 "continúa", "sigue por favor", "continuez", "vas-y", "ga door", "doorgaan", "كمّل", "كمل", "استمر",
                 "يلا كمل"):
        assert is_resume(said), said
    for said in ("stop", "open Word instead", "don't continue", "continue with the email to Dana and then send it",
                 "hmm", ""):
        assert not is_resume(said), said
    assert handback.is_filler("hmm") and handback.is_filler("uh") and not handback.is_filler("stop")


# --------------------------------------------------------------------------- the marker


def test_the_marker_shows_with_the_first_pointer_step_and_goes_with_the_handback():
    env = keeper()
    env.k.begin_step()
    assert env.marks == []
    env.k.post(click(5, 5))
    env.k.post(click(6, 6))
    assert env.marks == [True]
    env.k.end_step()
    fire(env)
    assert env.marks == [True, False]


def test_marker_place_stays_by_the_pointer_and_on_its_display():
    from voxling.ui.mouse_marker import OFFSET, marker_place

    screen = (0, 0, 1920, 1080)
    assert marker_place((100, 100), (200, 30), screen) == (100 + OFFSET, 100 + OFFSET)
    x, y = marker_place((1900, 1070), (200, 30), screen)
    assert x + 200 <= 1900 and y + 30 <= 1070  # flipped left and up near the corner
    x, _ = marker_place((-1500, 300), (200, 30), (-1920, 0, 1920, 1080))
    assert -1920 <= x <= -200


@pytest.fixture()
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_the_marker_widget_is_click_through_never_focused_and_kept_out_of_captures(qapp, monkeypatch):
    from PySide6.QtCore import Qt

    from voxling.ui import mouse_marker
    from voxling.win import shell as win_shell

    excluded: list[int] = []
    registered: list[int] = []
    monkeypatch.setattr(win_shell, "exclude_from_capture", lambda hwnd: excluded.append(hwnd) or True)
    monkeypatch.setattr(mouse_marker.win32, "is_windows", lambda: True)
    monkeypatch.setattr(mouse_marker.win32, "ensure_ex_style", lambda hwnd, style: True)
    ctx = SimpleNamespace(settings=Settings(), register_window=registered.append)
    m = mouse_marker.MouseMarker(ctx)
    flags = m.windowFlags()
    assert flags & Qt.WindowType.WindowTransparentForInput
    assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
    assert m.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert m.focusPolicy() == Qt.FocusPolicy.NoFocus
    m.set_state({"held": True})
    assert m.isVisible() and m.held
    assert excluded == [int(m.winId())] and m.excluded_from_capture()
    assert registered == [int(m.winId())]  # Voxling's own window: never a target
    m.set_state({"held": False})
    assert not m.isVisible()
    img = m.grab().toImage()  # it paints without errors
    assert img.width() > 100 and img.height() >= 30
    m.close()


def test_the_marker_follows_the_bridge(qapp, monkeypatch):
    from voxling.ui import mouse_marker, tray
    from voxling.ui.bridge import Bridge

    shown: list[bool] = []
    monkeypatch.setattr(mouse_marker.MouseMarker, "set_state", lambda self, st: shown.append(st["held"]))
    holder = SimpleNamespace(mouse_marker=None, ctx=SimpleNamespace(settings=Settings(), register_window=lambda h: None))
    b = Bridge()
    b.mouseHeld.connect(lambda st: tray.Tray._on_mouse_held(holder, st))
    b.mouseHeld.emit({"held": True})
    b.mouseHeld.emit({"held": False})
    assert shown == [True, False] and holder.mouse_marker is not None
    holder.mouse_marker.close()


# --------------------------------------------------------------------------- the settings


def test_the_settings_and_their_defaults():
    s = Settings()
    assert s.mouse_handback is True and s.pause_on_touch is True


def test_pause_cannot_be_turned_off_while_allow_everything_is_on(qapp):
    from voxling.ui import settings as settings_ui

    page = next((c for c in vars(settings_ui).values() if isinstance(c, type) and hasattr(c, "_on_pause_on_touch")),
                None)
    assert page is not None
    s = Settings()
    s.allow_all = "session"
    saved: list[tuple] = []
    fake = SimpleNamespace(ctx=SimpleNamespace(settings=s), _loading=False,
                           _set=lambda k, v: saved.append((k, v)),
                           pause_on_touch=SimpleNamespace(set_checked=lambda on: saved.append(("checked", on))))
    page._on_pause_on_touch(fake, False)
    assert saved == [("checked", True)] and s.pause_on_touch is True
    s.allow_all = "off"
    page._on_pause_on_touch(fake, False)
    assert saved[-1] == ("pause_on_touch", False)


# --------------------------------------------------------------------------- through the executor and the task loop


def _with_keeper(brain, shell, **settings):
    """Put a PointerKeeper (on fakes) in front of the task loop's fake input."""
    desk = Desk()
    desk.front = shell.front
    for k, v in settings.items():
        setattr(brain.d.settings, k, v)
    inner = brain.d.input_backend
    kp = PointerKeeper(inner, settings=brain.d.settings, activate=shell.activate, cursor=lambda: desk.pointer,
                       set_cursor=desk.set_cursor, front=lambda: shell.front, focused=lambda: 0,
                       usable=lambda h: h == 555, timer=lambda d, fn: ManualTimer(d, fn))
    brain.d.input_backend = kp
    return kp, desk


def test_drive_mode_presses_a_button_through_ui_automation_and_keeps_the_pointer():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #1"], ['done "x"']], mode_settings={"verify_done": False})
    run(brain.run("press search", "drive"))
    assert els.acts == [(1, "invoke", "")]
    assert inp.events == []  # the real pointer never moved


def test_drive_mode_still_uses_the_mouse_where_ui_automation_cannot():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click #1 right", "click #2"], ['done "x"']],
                                                       mode_settings={"verify_done": False})
    run(brain.run("right click and click the field", "drive"))
    assert els.acts == []  # a right click, and a click into a text field (where it lands puts the caret)
    assert sum(1 for e in inp.events if e.kind == "mouse_down") == 2


def test_a_task_puts_the_pointer_and_the_users_window_back_when_it_ends():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100", "click 120 100"], ['done "x"']],
                                                       mode_settings={"verify_done": False})
    shell.front = 555  # the user works in another window
    kp, desk = _with_keeper(brain, shell)
    run(brain.run("click twice", "drive"))
    assert sum(1 for e in inp.events if e.kind == "mouse_down") == 2
    assert shell.activated == [100, 555]  # brought forward once for the burst, then the user's window again
    last = inp.events[-1]
    assert (last.kind, last.x, last.y) == ("mouse_move", 640, 400) and kp.handbacks == 1


def test_a_task_paused_by_the_user_waits_for_continue():
    brain, cap, shell, els, inp, ev, planner, _ = make([["click 100 100", "click 120 100"], ['done "x"']],
                                                       mode_settings={"verify_done": False})
    kp, desk = _with_keeper(brain, shell)
    first = {"done": False}
    end_step = kp.end_step

    def ended():
        end_step()
        if not first["done"]:
            first["done"] = True
            kp.user_input("mouse_move")  # the user grabs the mouse right after the first click, before the next

    kp.end_step = ended

    async def main():
        task = asyncio.ensure_future(brain.run("click twice", "drive"))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if kp.paused:
                break
        await asyncio.sleep(0.3)
        assert kp.paused and not task.done()
        assert sum(1 for e in inp.events if e.kind == "mouse_down") == 1  # nothing more until "continue"
        kp.resume()
        return await asyncio.wait_for(task, 5)

    out = run(main())
    assert out.state == "done"
    assert sum(1 for e in inp.events if e.kind == "mouse_down") == 2


def test_a_step_cut_short_by_the_user_reports_paused():
    brain, cap, shell, els, inp, ev, planner, _ = make([['type "hello world, this is long"'], ['done "x"']],
                                                       mode_settings={"verify_done": False})
    kp, desk = _with_keeper(brain, shell)
    original = inp.post

    def post(events):
        original(events)
        kp.user_input("key")  # the user types over Voxling

    inp.post = post

    async def main():
        task = asyncio.ensure_future(brain.run("type it", "drive"))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if kp.paused:
                break
        await asyncio.sleep(0.2)
        assert not task.done()  # the cut-short step waits for the user's word before it reports
        typed = len(inp.events)
        kp.resume()
        await asyncio.wait_for(task, 5)
        return typed

    typed = run(main())
    assert typed == 1  # the text went in as one piece; nothing after the user's touch
    first = ev.tasks[-1]["steps"][0]
    assert first["state"] == "failed" and "Paused" in first["detail"]


def test_live_steps_answer_paused_at_once():
    from voxling.brain.executor import Executor, TurnContext
    from voxling.core.commands import parse_line
    from tests.test_brain_loop import Events, FakeCapture, FakeElements, FakeMonitor, FakeShell
    from voxling.core.safety import SafetyGate

    s = Settings()
    s.drive_allowed = True
    shell = FakeShell()
    inner = FakeInput()
    kp = PointerKeeper(inner, settings=s, cursor=lambda: (1, 1), set_cursor=lambda x, y: True, front=lambda: 100,
                       focused=lambda: 0, usable=lambda h: False, timer=lambda d, fn: ManualTimer(d, fn))
    kp.begin_step()
    kp.post(click(1, 1))
    kp.user_input("mouse_button")
    ex = Executor(settings=s, capture=FakeCapture(), elements=FakeElements(), shell=shell, input_backend=kp,
                  monitor=FakeMonitor(), gate=SafetyGate(), events=Events())
    ctx = TurnContext(mode="drive", wait_on_pause=False)
    res = run(ex.run(parse_line("press enter"), ctx))
    assert not res.ok and res.error == "paused" and "continue" in res.detail
    ctx = TurnContext(mode="background", wait_on_pause=False)  # a UI Automation step holds too
    res = run(ex.run(parse_line("click 10 10"), ctx))
    assert res.error == "paused"


def test_keeper_of_only_finds_a_keeper():
    assert keeper_of(FakeInput()) is None
    env = keeper()
    assert keeper_of(env.k) is env.k
    assert env.k.name == "fake" and env.k.held() == ((), ())


# --------------------------------------------------------------------------- the controller


def test_the_controller_pauses_says_it_once_and_continue_resumes():
    from tests.test_audit2_controller import make_controller

    async def main():
        c, rec = make_controller()
        env = keeper()
        c.input = env.k
        said: list[str] = []
        c.events.say = said.append  # type: ignore[method-assign]
        env.k.begin_step()
        env.k.post(click(1, 1))
        c._user_input("mouse_move")
        c._user_input("mouse_move")
        assert env.k.paused
        assert said == [handback.PAUSED_MOUSE]  # once
        assert ("paused", "Paused") in rec.states
        await c._handle_request("continue")
        assert not env.k.paused
        return c

    run(main())


def test_the_controller_ends_the_pause_when_the_user_asks_for_something_else():
    from tests.test_audit2_controller import make_controller

    async def main():
        c, rec = make_controller()
        env = keeper()
        c.input = env.k
        c.events.say = lambda text: None  # type: ignore[method-assign]
        env.k.begin_step()
        env.k.post(click(1, 1))
        c._user_input("key")
        assert c._answer_pause("hmm") is False and env.k.paused  # a sound asks nothing
        assert c._answer_pause("open notepad instead") is False and not env.k.paused

    run(main())


# --------------------------------------------------------------------------- the screen worker


def test_the_screen_worker_asks_for_the_mouse_only_when_a_step_really_needs_it():
    from voxling.brain.computer_use import Action
    from tests.test_screen_worker import make as make_worker

    button = Element(n=4, role="button", name="OK", rect=(60, 60, 40, 20), screen_rect=(160, 110, 40, 20),
                     actions=frozenset({"invoke"}))
    w, inp, events, elements, _, _ = make_worker([
        [Action("click", {"x": 70, "y": 70})],
        [Action("finish", {"success": True, "summary": "ok"})],
    ], mode="background", policy="ask", els=[button])
    out = run(w.run("press OK"))
    assert out.state == "done"
    assert elements.acts == [(4, "invoke", "")] and not events.confirms and not inp.events


# --------------------------------------------------------------------------- one real test (opt-in)


@pytest.mark.skipif(os.environ.get("VOXLING_REAL_INPUT_TESTS") != "1" or sys.platform != "win32",
                    reason="moves the real pointer: set VOXLING_REAL_INPUT_TESTS=1 to run it")
def test_real_pointer_goes_back_after_clicking_a_window_this_test_made(qapp):
    """Clicks a button on a window this test creates, through the real SendInput, then checks the pointer is put
    back where it was. Never touches any other window."""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QCursor, QGuiApplication
    from PySide6.QtWidgets import QPushButton, QWidget

    from voxling.win.input import SendInputBackend

    win = QWidget()
    win.setWindowTitle("Voxling pointer test")
    win.resize(320, 200)
    pressed: list[bool] = []
    btn = QPushButton("Press", win)
    btn.setGeometry(100, 80, 120, 40)
    btn.clicked.connect(lambda: pressed.append(True))
    win.show()
    win.raise_()
    win.activateWindow()
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.02)
    dpr = win.devicePixelRatioF() or 1.0
    centre = btn.mapToGlobal(QPoint(60, 20))
    target = (round(centre.x() * dpr), round(centre.y() * dpr))
    start = handback.cursor_pos()
    assert start is not None
    kp = PointerKeeper(SendInputBackend(), settings=Settings(), timer=lambda d, fn: ManualTimer(d, fn))
    try:
        kp.begin_step()
        kp.post([InputEvent("mouse_move", x=target[0], y=target[1]), InputEvent("sleep", ms=40),
                 InputEvent("mouse_down", x=target[0], y=target[1]), InputEvent("sleep", ms=30),
                 InputEvent("mouse_up", x=target[0], y=target[1])])
        kp.end_step()
        for _ in range(20):
            qapp.processEvents()
            time.sleep(0.02)
        assert kp.end_burst(front=False)
        assert handback.cursor_pos() == start
        assert pressed, "the click did not reach the test's own button"
    finally:
        kp.inner.release_all()
        win.close()
        _ = (QCursor, QGuiApplication)
