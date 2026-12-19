"""Tests for voxling.win.hooks.

The state machines are driven with synthetic events. One integration test
installs the real (listen-only) hooks for a moment and runs the probe, which
injects a single tagged zero-distance mouse move: the pointer does not move.
"""
from __future__ import annotations

import sys
import threading
import time

import pytest

from voxling.win import hooks
from voxling.win.hooks import (
    ChordTracker,
    EscapeTwice,
    HookCore,
    InputMonitor,
    PointerGuard,
    Throttle,
    parse_hotkey,
)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")

LCTRL, RCTRL, LSHIFT, LALT, LWIN, RWIN = 0xA2, 0xA3, 0xA0, 0xA4, 0x5B, 0x5C
SPACE, ESC, F9, A, D = 0x20, 0x1B, 0x78, 0x41, 0x44

CTRL_WIN = parse_hotkey("ctrl+win")
CTRL_SPACE = parse_hotkey("ctrl+space")
PANEL = parse_hotkey("ctrl+alt+space")


def run(tracker: ChordTracker, *steps):
    """steps: (vk, down) pairs -> list of (swallow, actions)."""
    return [(o.swallow, o.actions) for o in (tracker.key(vk, down) for vk, down in steps)]


# --------------------------------------------------------------------------- Esc twice


def test_escape_twice_within_a_second():
    e = EscapeTwice(1.0)
    assert e.key_down(10.0) is False
    e.key_up()
    assert e.key_down(10.6) is True


def test_escape_too_slow_does_not_fire_and_restarts_the_pair():
    e = EscapeTwice(1.0)
    assert e.key_down(10.0) is False
    e.key_up()
    assert e.key_down(11.2) is False  # too late: this is the first of a new pair
    e.key_up()
    assert e.key_down(11.9) is True


def test_escape_auto_repeat_is_one_press():
    e = EscapeTwice(1.0)
    assert e.key_down(10.0) is False
    for i in range(1, 30):  # held down: Windows repeats the key-down
        assert e.key_down(10.0 + i * 0.03) is False
    e.key_up()
    assert e.key_down(11.0) is True  # within a second of the first press


def test_escape_third_press_starts_over():
    e = EscapeTwice(1.0)
    e.key_down(1.0); e.key_up()
    assert e.key_down(1.3) is True
    e.key_up()
    assert e.key_down(1.5) is False
    e.key_up()
    assert e.key_down(1.8) is True


def test_escape_recovers_from_a_lost_key_up():
    e = EscapeTwice(1.0)
    assert e.key_down(1.0) is False  # the key-up is lost (e.g. a UAC prompt took the keyboard)
    assert e.key_down(20.0) is False  # clearly a new press, not auto-repeat
    e.key_up()
    assert e.key_down(20.5) is True


# --------------------------------------------------------------------------- throttle and pointer


def test_throttle_is_per_kind():
    t = Throttle(0.1)
    assert t.allow("key", 1.00)
    assert not t.allow("key", 1.05)
    assert t.allow("wheel", 1.05)
    assert t.allow("key", 1.10)
    assert not t.allow("wheel", 1.12)


def test_pointer_guard_tolerance():
    g = PointerGuard(tolerance_px=6)
    assert g.user_move(100, 100, 1.00) is False  # first sighting: this is where the pointer rests
    assert g.user_move(103, 102, 1.01) is False
    assert g.user_move(106, 100, 1.02) is False  # exactly at the tolerance
    assert g.user_move(107, 100, 1.03) is True  # beyond it
    assert g.user_move(109, 100, 1.04) is False  # measured from the new position
    assert g.user_move(120, 100, 1.05) is True


def test_pointer_guard_measures_from_where_voxling_put_the_pointer():
    g = PointerGuard(tolerance_px=6)
    g.user_move(0, 0, 1.0)
    g.ours(-800, 400, 1.1)  # Voxling moved the pointer (a tagged event) to the other display
    assert g.user_move(-797, 402, 1.2) is False  # the user's hand resting on the mouse
    assert g.user_move(-780, 402, 1.25) is True
    g.ours(500, 500, 2.0)
    assert g.user_move(503, 503, 2.05) is False


def test_pointer_guard_ignores_slow_drift_between_rests():
    g = PointerGuard(tolerance_px=6, rest_s=0.4)
    g.user_move(100, 100, 1.0)
    x = 100
    for i in range(1, 12):  # a nudge of 3 px every second never exceeds the tolerance from its resting place
        x += 3
        assert g.user_move(x, 100, 1.0 + i) is False
    assert g.user_move(x + 10, 100, 12.05) is True  # a real movement


# --------------------------------------------------------------------------- hotkey parsing


def test_parse_hotkey():
    assert CTRL_WIN.mods == {"ctrl", "win"} and CTRL_WIN.trigger_vk is None and CTRL_WIN.needs_mask
    assert CTRL_SPACE.mods == {"ctrl"} and CTRL_SPACE.trigger_vk == SPACE and not CTRL_SPACE.needs_mask
    assert PANEL.mods == {"ctrl", "alt"} and PANEL.trigger_vk == SPACE and PANEL.needs_mask
    f9 = parse_hotkey("F9")
    assert f9.mods == frozenset() and f9.trigger_vk == F9
    assert parse_hotkey("Control + Windows").mods == {"ctrl", "win"}
    assert parse_hotkey("") is None and parse_hotkey("   ") is None and parse_hotkey(None) is None


@pytest.mark.parametrize("bad", ["ctrl+a+b", "ctrl+notakey", "a+b"])
def test_parse_hotkey_rejects_nonsense(bad):
    with pytest.raises(ValueError):
        parse_hotkey(bad)


# --------------------------------------------------------------------------- modifier-only chord


def test_modifier_chord_down_when_all_held_up_when_any_released():
    t = ChordTracker(CTRL_WIN, PANEL)
    assert run(t, (LCTRL, True)) == [(False, ())]
    assert run(t, (LWIN, True)) == [(False, ("talk_down", "mask"))]  # mask: no Start menu on release
    assert t.talk_active
    assert run(t, (LWIN, True), (LCTRL, True)) == [(False, ()), (False, ())]  # auto-repeat
    assert run(t, (LCTRL, False)) == [(False, ("talk_up",))]
    assert not t.talk_active
    assert run(t, (LWIN, False)) == [(False, ())]
    # Other order, right-hand keys.
    assert run(t, (RWIN, True), (RCTRL, True)) == [(False, ()), (False, ("talk_down", "mask"))]
    assert run(t, (RWIN, False)) == [(False, ("talk_up",))]
    assert run(t, (RWIN, True)) == [(False, ("talk_down", "mask"))]  # pressing it again talks again
    assert run(t, (RCTRL, False), (RWIN, False)) == [(False, ("talk_up",)), (False, ())]
    assert t.held_modifiers() == frozenset()


def test_modifier_chord_needs_exactly_those_modifiers():
    t = ChordTracker(CTRL_WIN, None)
    assert run(t, (LSHIFT, True), (LCTRL, True), (LWIN, True)) == [(False, ())] * 3  # ctrl+shift+win is not it
    assert run(t, (LSHIFT, False)) == [(False, ())]  # releasing down to the chord does not start a hold
    run(t, (LCTRL, False), (LWIN, False))
    # A letter is already held: not a clean chord.
    assert run(t, (A, True), (LCTRL, True), (LWIN, True)) == [(False, ())] * 3
    run(t, (A, False), (LCTRL, False), (LWIN, False))
    assert run(t, (LCTRL, True), (LWIN, True))[-1] == (False, ("talk_down", "mask"))


def test_modifier_chord_ends_when_another_key_joins():
    t = ChordTracker(CTRL_WIN, None)
    run(t, (LCTRL, True), (LWIN, True))
    assert run(t, (D, True)) == [(False, ("talk_up",))]  # Ctrl+Win+D is a Windows shortcut: pass it on
    assert run(t, (D, False), (LWIN, False), (LCTRL, False)) == [(False, ())] * 3
    run(t, (LCTRL, True), (LWIN, True))
    assert run(t, (LSHIFT, True)) == [(False, ("talk_up",))]  # an extra modifier too


def test_holding_both_ctrl_keys_keeps_the_chord():
    t = ChordTracker(CTRL_WIN, None)
    run(t, (LCTRL, True), (RCTRL, True), (LWIN, True))
    assert t.talk_active
    assert run(t, (RCTRL, False)) == [(False, ())]  # ctrl is still held with the other hand
    assert run(t, (LCTRL, False)) == [(False, ("talk_up",))]


# --------------------------------------------------------------------------- chords with a trigger key


def test_trigger_chord_swallows_the_trigger_key():
    t = ChordTracker(CTRL_SPACE, PANEL)
    assert run(t, (LCTRL, True)) == [(False, ())]
    assert run(t, (SPACE, True)) == [(True, ("talk_down",))]
    assert run(t, (SPACE, True), (SPACE, True)) == [(True, ()), (True, ())]  # auto-repeat stays swallowed
    assert run(t, (SPACE, False)) == [(True, ("talk_up",))]
    assert run(t, (LCTRL, False)) == [(False, ())]
    # A plain space afterwards is typed normally.
    assert run(t, (SPACE, True), (SPACE, False)) == [(False, ()), (False, ())]


def test_trigger_chord_ends_when_the_modifier_is_released_first():
    t = ChordTracker(CTRL_SPACE, None)
    run(t, (LCTRL, True), (SPACE, True))
    assert run(t, (LCTRL, False)) == [(False, ("talk_up",))]
    # Space is still physically down: keep it away from the app until it is released.
    assert run(t, (SPACE, True), (SPACE, False)) == [(True, ()), (True, ())]
    assert not t.talk_active


def test_single_key_hotkey():
    t = ChordTracker(parse_hotkey("f9"), None)
    assert run(t, (F9, True), (F9, True), (F9, False)) == [(True, ("talk_down",)), (True, ()), (True, ("talk_up",))]
    assert run(t, (LCTRL, True), (F9, True)) == [(False, ()), (False, ())]  # ctrl+f9 is something else


def test_panel_fires_once_per_press():
    t = ChordTracker(CTRL_WIN, PANEL)
    run(t, (LCTRL, True), (LALT, True))
    assert run(t, (SPACE, True)) == [(True, ("panel", "mask"))]
    assert run(t, (SPACE, True), (SPACE, True), (SPACE, False)) == [(True, ()), (True, ()), (True, ())]
    assert run(t, (SPACE, True), (SPACE, False)) == [(True, ("panel", "mask")), (True, ())]
    run(t, (LALT, False))
    assert run(t, (SPACE, True)) == [(False, ())]  # ctrl+space is not the panel hotkey


def test_talk_and_panel_sharing_a_trigger_are_told_apart_by_modifiers():
    t = ChordTracker(CTRL_SPACE, PANEL)
    assert run(t, (LCTRL, True), (LALT, True), (SPACE, True))[-1] == (True, ("panel", "mask"))
    run(t, (SPACE, False), (LALT, False))
    assert run(t, (SPACE, True))[-1] == (True, ("talk_down",))


def test_reconfigure_and_drop_end_an_active_hold():
    t = ChordTracker(CTRL_WIN, PANEL)
    run(t, (LCTRL, True), (LWIN, True))
    assert t.configure(CTRL_SPACE, None) == ("talk_up",)
    assert t.configure(CTRL_WIN, PANEL) == ()
    run(t, (LCTRL, False), (LWIN, False))
    run(t, (LCTRL, True), (LWIN, True))
    assert t.held_modifiers() == {"ctrl", "win"}
    assert t.drop(A) == ()  # not held
    assert t.drop(LWIN) == ("talk_up",)  # its key-up was lost (Win+L, a UAC prompt...)
    assert t.held_modifiers() == {"ctrl"}


def test_no_hotkeys_means_nothing_is_swallowed():
    t = ChordTracker(None, None)
    steps = [(LCTRL, True), (LWIN, True), (SPACE, True), (SPACE, False), (LWIN, False), (LCTRL, False)]
    assert run(t, *steps) == [(False, ())] * len(steps)


# --------------------------------------------------------------------------- the whole decision core


def core() -> HookCore:
    return HookCore(CTRL_WIN, PANEL, pointer_tolerance_px=6)


def test_core_escape_twice_only_for_the_user():
    c = core()
    assert c.key_event(ESC, True, False, 1.0) == (False, ())
    c.key_event(ESC, False, False, 1.05)
    assert c.key_event(ESC, True, False, 1.4) == (False, ("escape_twice",))
    c.key_event(ESC, False, False, 1.45)
    # Voxling's own Esc presses (tagged) never count.
    c2 = core()
    for i in range(4):
        assert c2.key_event(ESC, True, True, 1.0 + i * 0.1) == (False, ())
        assert c2.key_event(ESC, False, True, 1.05 + i * 0.1) == (False, ())
    # A tagged Esc between two user presses does not break the pair either.
    c3 = core()
    c3.key_event(ESC, True, False, 1.0); c3.key_event(ESC, False, False, 1.1)
    c3.key_event(ESC, True, True, 1.2); c3.key_event(ESC, False, True, 1.3)
    assert c3.key_event(ESC, True, False, 1.5) == (False, ("escape_twice",))


def test_core_user_keys_count_but_hotkey_modifiers_and_escape_do_not():
    c = core()
    assert c.key_event(A, True, False, 1.0) == (False, ("user:key",))
    assert c.key_event(A, False, False, 1.02) == (False, ())  # key-ups are not activity
    assert c.key_event(A, True, False, 1.05) == (False, ())  # throttled: one per 100 ms
    assert c.key_event(D, True, False, 1.2) == (False, ("user:key",))
    c.key_event(A, False, False, 1.3); c.key_event(D, False, False, 1.3)
    assert c.key_event(LCTRL, True, False, 2.0) == (False, ())  # part of ctrl+win / ctrl+alt+space
    assert c.key_event(LALT, True, False, 2.2) == (False, ())
    c.key_event(LCTRL, False, False, 2.3); c.key_event(LALT, False, False, 2.3)
    assert c.key_event(LSHIFT, True, False, 3.0) == (False, ("user:key",))  # shift is in no hotkey
    c.key_event(LSHIFT, False, False, 3.1)
    assert c.key_event(ESC, True, False, 4.0) == (False, ())
    # Tagged keys are Voxling typing.
    assert c.key_event(A, True, True, 5.0) == (False, ())
    assert c.chords.held_modifiers() == frozenset()


def test_core_talk_and_panel_actions():
    c = core()
    c.key_event(LCTRL, True, False, 1.0)
    assert c.key_event(LWIN, True, False, 1.1) == (False, ("talk_down", "mask"))
    assert c.chords.held_modifiers() == {"ctrl", "win"}
    assert c.key_event(LWIN, False, False, 2.0) == (False, ("talk_up",))
    c.key_event(LALT, True, False, 3.0)
    assert c.key_event(SPACE, True, False, 3.1) == (True, ("panel", "mask"))  # swallowed, and not "user:key"
    assert c.key_event(SPACE, False, False, 3.2) == (True, ())
    # The tagged mask key answers the keyboard probe and is otherwise ignored.
    assert c.key_event(hooks.VK_MASK, True, True, 3.5) == (False, ("probe_key",))
    assert c.key_event(hooks.VK_MASK, False, True, 3.5) == (False, ())
    # Voxling holding ctrl+win itself (tagged) is not a talk request.
    c2 = core()
    assert c2.key_event(LCTRL, True, True, 1.0) == (False, ())
    assert c2.key_event(LWIN, True, True, 1.1) == (False, ())
    assert c2.chords.held_modifiers() == frozenset()


def test_core_mouse_events():
    c = core()
    assert c.mouse_event("move", 100, 100, False, 1.0) == ()
    assert c.mouse_event("move", 104, 100, False, 1.01) == ()
    assert c.mouse_event("move", 140, 100, False, 1.02) == ("user:mouse_move",)
    assert c.mouse_event("move", 180, 100, False, 1.05) == ()  # throttled
    assert c.mouse_event("move", 220, 100, False, 1.20) == ("user:mouse_move",)
    assert c.mouse_event("button", 220, 100, False, 1.21) == ("user:mouse_button",)
    assert c.mouse_event("button", 220, 100, False, 1.25) == ()
    assert c.mouse_event("wheel", 220, 100, False, 1.26) == ("user:wheel",)
    # Voxling's own events: never user activity; a tagged move answers the probe and re-anchors the pointer.
    assert c.mouse_event("button", 0, 0, True, 2.0) == ()
    assert c.mouse_event("wheel", 0, 0, True, 2.0) == ()
    assert c.mouse_event("move", 900, 900, True, 2.0) == ("probe",)
    assert c.mouse_event("move", 903, 903, False, 2.5) == ()
    assert c.mouse_event("move", 950, 903, False, 2.55) == ("user:mouse_move",)


# --------------------------------------------------------------------------- InputMonitor without hooks


class Calls:
    def __init__(self) -> None:
        self.log: list[str] = []
        self.event = threading.Event()

    def add(self, name: str) -> None:
        self.log.append(name)
        self.event.set()

    def monitor(self, **kw) -> InputMonitor:
        return InputMonitor(
            on_escape_twice=lambda: self.add("escape_twice"),
            on_user_input=lambda kind: self.add("user:" + kind),
            on_talk_down=lambda: self.add("talk_down"),
            on_talk_up=lambda: self.add("talk_up"),
            on_panel=lambda: self.add("panel"),
            **kw,
        )


def test_monitor_defaults_and_actions(monkeypatch):
    injected: list = []
    monkeypatch.setattr(hooks, "_inject", lambda inputs: injected.append(inputs) or len(inputs))
    calls = Calls()
    m = calls.monitor()
    assert m.error == "" and m.healthy() is False  # not started
    assert m.held_modifiers() == frozenset()
    m._run_actions(
        ("talk_down", "mask", "talk_up", "panel", "escape_twice", "user:key", "user:wheel", "probe", "probe_key")
    )
    assert calls.log == ["talk_down", "talk_up", "panel", "escape_twice", "user:key", "user:wheel"]
    assert len(injected) == 1 and [i.ki.wVk for i in injected[0]] == [hooks.VK_MASK, hooks.VK_MASK]
    assert all(i.ki.dwExtraInfo == hooks.OUR_TAG for i in injected[0])  # the mask key is tagged as ours
    assert m._probe_seen.is_set() and m._probe_key_seen.is_set()


def test_monitor_callback_errors_do_not_escape():
    def boom(*_a):
        raise RuntimeError("callback bug")

    m = InputMonitor(on_escape_twice=boom, on_user_input=boom, on_talk_down=boom, on_talk_up=boom)
    m._run_actions(("escape_twice", "user:key", "talk_down", "talk_up", "panel"))  # no on_panel: ignored


def test_monitor_set_hotkeys(monkeypatch):
    monkeypatch.setattr(hooks, "_inject", lambda inputs: len(inputs))
    calls = Calls()
    m = calls.monitor(talk_hotkey="ctrl+win", panel_hotkey="ctrl+alt+space")
    core_ = m._core
    core_.key_event(LCTRL, True, False, 1.0)
    core_.key_event(LWIN, True, False, 1.1)
    assert m.held_modifiers() == {"ctrl", "win"}
    with pytest.raises(ValueError):
        m.set_hotkeys("ctrl+a+b", "ctrl+alt+space")
    assert core_.chords.talk == CTRL_WIN  # unchanged after a bad hotkey
    m.set_hotkeys("f9", "")
    assert calls.log == ["talk_up"]  # the hold in progress ended
    assert core_.chords.talk.trigger_vk == F9 and core_.chords.panel is None
    core_.key_event(LCTRL, False, False, 1.5)
    core_.key_event(LWIN, False, False, 1.5)
    assert core_.key_event(F9, True, False, 2.0) == (True, ("talk_down",))


def test_monitor_stop_ends_a_hold_and_forgets_held_keys(monkeypatch):
    monkeypatch.setattr(hooks, "_inject", lambda inputs: len(inputs))
    calls = Calls()
    m = calls.monitor()
    m._core.key_event(LCTRL, True, False, 1.0)
    m._core.key_event(LWIN, True, False, 1.1)
    assert m._core.chords.talk_active
    m.stop()  # never started: still safe, and the microphone is not left open
    assert calls.log == ["talk_up"]
    assert m.held_modifiers() == frozenset() and not m._core.chords.talk_active
    m.stop()
    assert calls.log == ["talk_up"]


def test_monitor_off_windows_reports_an_error(monkeypatch):
    monkeypatch.setattr(hooks.sys, "platform", "linux")
    m = Calls().monitor()
    m.start()
    assert m.healthy() is False and "Windows" in m.error
    assert m.probe(0.01) is False
    m.stop()


def test_monitor_survives_a_bad_hotkey_in_settings():
    m = Calls().monitor(talk_hotkey="ctrl+a+b", panel_hotkey="ctrl+alt+space")
    assert "ctrl+a+b" in m.hotkey_error
    assert m._core.chords.talk is None and m._core.chords.panel == PANEL  # the bad one is off, the rest works
    assert m._core.key_event(ESC, True, False, 1.0) == (False, ())
    m._core.key_event(ESC, False, False, 1.1)
    assert m._core.key_event(ESC, True, False, 1.3) == (False, ("escape_twice",))
    m.set_hotkeys("ctrl+win", "ctrl+alt+space")
    assert m.hotkey_error == ""


def test_monitor_note_pointer():
    m = Calls().monitor()
    m.note_pointer(500, 500)
    assert m._core.mouse_event("move", 503, 501, False, time.monotonic()) == ()
    assert m._core.mouse_event("move", 560, 501, False, time.monotonic()) == ("user:mouse_move",)


# --------------------------------------------------------------------------- the real hooks


@windows_only
def test_real_hooks_start_probe_and_stop():
    calls = Calls()
    # No hotkeys: the hooks only listen and never swallow anything the person at this PC types.
    m = calls.monitor(talk_hotkey="", panel_hotkey="")
    try:
        m.start()
        assert m.error == ""
        assert m.healthy()
        m.start()  # idempotent
        from voxling.win.capture import ScreenCapture

        cap = ScreenCapture()
        before = cap.cursor_pos()
        assert m.probe(timeout=1.0), m.error  # one tagged zero-distance move, seen by the mouse hook
        seen_at = m._core.pointer._anchor  # where the hook saw Voxling's move land
        after = cap.cursor_pos()
        if before == after:  # the person at this PC was not moving the mouse just then
            assert seen_at == before, "the probe's absolute move did not land exactly on the pointer"
        assert m.probe(timeout=1.0)
        # Reinstalling keeps it working.
        assert m._reinstall()
        assert m.healthy()
        assert m.probe(timeout=1.0)
        assert isinstance(m.held_modifiers(), frozenset)
        # The probe is Voxling's own event: it is never reported as the user's.
        assert "escape_twice" not in calls.log
    finally:
        m.stop()
    assert m.healthy() is False
    assert m.probe(timeout=0.05) is False  # stopped on purpose: no silent restart
    m.stop()  # idempotent


@windows_only
def test_real_hooks_can_be_restarted():
    m = Calls().monitor(talk_hotkey="", panel_hotkey="")
    try:
        m.start()
        assert m.healthy()
        m.stop()
        assert not m.healthy()
        m.start()
        assert m.healthy() and m.probe(timeout=1.0)
    finally:
        m.stop()
    names = {t.name for t in threading.enumerate()}
    assert "voxling-hooks" not in names and "voxling-hooks-dispatch" not in names
