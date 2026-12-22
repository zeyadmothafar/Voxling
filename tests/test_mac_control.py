import os
from dataclasses import replace
from types import SimpleNamespace

import pytest

from voxling.mac.control import ControlError, NativeControl, TargetApp, _EVENT_TAG, _QuartzControl

_TARGET = TargetApp(2417, "com.example.notes", "Notes", 100.0)
_OTHER = TargetApp(5869, "com.example.browser", "Browser", 200.0)


class FakeControl:
    def __init__(self):
        self.front = _TARGET.pid
        self.apps = {_TARGET.pid: _TARGET, _OTHER.pid: _OTHER}
        self.permitted = True
        self.point_visible = True
        self.user_event = 0
        self.focus_passthrough = True
        self.prepared = []
        self.posted = []
        self.activated = []

    def allowed(self):
        return self.permitted

    def application(self, pid):
        return self.apps.get(pid)

    def frontmost_pid(self):
        return self.front

    def activity(self):
        return self.user_event

    def activate(self, target):
        self.activated.append(target)
        if self.focus_passthrough:
            self.front = target.pid
        return True

    def wait_for_focus(self):
        self.front = _OTHER.pid

    def windows(self):
        return [(404, 0, (0, 0, 100, 100)), (_OTHER.pid, 2, (0, 0, 100, 100)),
                (_TARGET.pid, 0, (0, 0, 100, 100)), (_OTHER.pid, 0, (0, 0, 100, 100))]

    def point_in_window(self, point, pid):
        return self.point_visible and self.front == pid

    def click_events(self, point):
        self.prepared.append(point)
        return "mouse_down", "mouse_up"

    def key_events(self, keycode, modifier):
        self.prepared.append((keycode, modifier))
        return "key_down", "key_up"

    def post(self, pid, pair):
        self.posted.append((pid, pair))


def test_frontmost_and_previous_app():
    backend = FakeControl()
    control = NativeControl(backend)
    assert control.frontmost() == _TARGET
    assert control.previous_app() == _TARGET
    backend.front = os.getpid()
    assert control.frontmost() is None
    assert control.previous_app() == _TARGET
    backend.front = 404
    assert control.previous_app() is None


def test_click_restores_only_own_focus_and_posts_one_pair():
    backend = FakeControl()
    control = NativeControl(backend)
    backend.front = os.getpid()
    control.click(_TARGET, -150.5, 45, restore_focus=True)
    assert backend.activated == [_TARGET]
    assert backend.prepared == [(-150.5, 45.0)]
    assert backend.posted == [(_TARGET.pid, ("mouse_down", "mouse_up"))]
    backend.front = _OTHER.pid
    with pytest.raises(ControlError, match="no longer in front"):
        control.click(_TARGET, 5, 6, restore_focus=True)
    assert backend.activated == [_TARGET]
    assert len(backend.posted) == 1


def test_navigation_allowlist_and_modifier():
    backend = FakeControl()
    control = NativeControl(backend)
    control.navigate(_TARGET, "back")
    control.navigate(_TARGET, "tab_previous")
    assert backend.prepared == [(33, "command"), (48, "shift")]
    assert backend.posted == [(_TARGET.pid, ("key_down", "key_up"))] * 2
    with pytest.raises(ControlError, match="could not complete"):
        control.navigate(_TARGET, "cmd+q")
    assert len(backend.posted) == 2


@pytest.mark.parametrize("point", [(float("nan"), 0), (0, float("inf")), ("1", 5), (True, 12)])
def test_invalid_click_points_fail_closed(point):
    backend = FakeControl()
    with pytest.raises(ControlError, match="could not complete"):
        NativeControl(backend).click(_TARGET, *point)
    assert backend.prepared == backend.posted == []


def test_missing_permission_stale_app_and_obscured_click_are_refused():
    backend = FakeControl()
    control = NativeControl(backend)
    backend.permitted = False
    with pytest.raises(ControlError, match="Accessibility"):
        control.click(_TARGET, 5, 6)
    backend.permitted = True
    backend.apps[_TARGET.pid] = replace(_TARGET, launched_at=_TARGET.launched_at + 1)
    with pytest.raises(ControlError, match="app has changed"):
        control.click(_TARGET, 5, 6)
    backend.apps[_TARGET.pid] = _TARGET
    backend.point_visible = False
    with pytest.raises(ControlError, match="no longer visible"):
        control.click(_TARGET, 5, 6)
    assert backend.posted == []


def test_foreground_switch_during_activation_stops_posting():
    backend = FakeControl()
    backend.front = os.getpid()
    backend.focus_passthrough = False
    with pytest.raises(ControlError, match="no longer in front"):
        NativeControl(backend).navigate(_TARGET, "forward", restore_focus=True)
    assert backend.posted == []


def test_new_hardware_input_between_check_and_post_cancels():
    backend = FakeControl()
    original = backend.click_events

    def interrupted(point):
        backend.user_event += 1
        return original(point)

    backend.click_events = interrupted
    with pytest.raises(ControlError, match="took over"):
        NativeControl(backend).click(_TARGET, 5, 6)
    assert backend.posted == []


def test_explicit_cancellation_skips_activation():
    backend = FakeControl()
    backend.front = os.getpid()
    with pytest.raises(ControlError, match="took over"):
        NativeControl(backend).navigate(_TARGET, "escape", restore_focus=True, cancelled=lambda: True)
    assert backend.activated == backend.posted == []


def test_point_is_checked_against_first_visible_window_on_an_active_display():
    native = object.__new__(_QuartzControl)
    native.quartz = SimpleNamespace(CGGetDisplaysWithPoint=lambda *_: (0, (1,), 1))
    native.windows = lambda: iter([
        (_OTHER.pid, 4, (-15, 10, 10, 10)),
        (_TARGET.pid, 0, (-120, 0, 120, 100)),
    ])
    assert native.point_in_window((-10, 80), _TARGET.pid)
    assert not native.point_in_window((-10, 15), _TARGET.pid)
    assert not native.point_in_window((0, 80), _TARGET.pid)
    native.quartz.CGGetDisplaysWithPoint = lambda *_: (0, (), 0)
    assert not native.point_in_window((-10, 80), _TARGET.pid)


def test_quartz_events_are_prepared_before_pid_targeted_post():
    native = object.__new__(_QuartzControl)
    created, flags, fields, posted = [], [], [], []

    def create_key(source, keycode, down):
        event = (keycode, down)
        created.append(event)
        return event

    native.quartz = SimpleNamespace(
        CGEventCreateKeyboardEvent=create_key,
        kCGEventFlagMaskCommand=1,
        kCGEventFlagMaskShift=2,
        kCGEventSourceUserData=3,
        CGEventSetFlags=lambda *args: flags.append(args),
        CGEventSetIntegerValueField=lambda *args: fields.append(args),
        CGEventPostToPid=lambda *args: posted.append(args),
    )
    events = native.key_events(33, "command")
    assert created == [(33, True), (33, False)] and posted == []
    assert flags == [(event, 1) for event in events]
    assert fields == [(event, 3, _EVENT_TAG) for event in events]
    native.post(_TARGET.pid, events)
    assert posted == [(_TARGET.pid, event) for event in events]
