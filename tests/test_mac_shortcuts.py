from types import SimpleNamespace

import pytest

from voxling.mac import shortcuts
from voxling.mac.control import ControlError, _EVENT_TAG
from voxling.mac.shortcuts import GlobalShortcuts, _Session, _ShortcutState


def _key(state, code, now, chord="plain", *, down=True, repeat=False):
    return state.key(code, chord, down=down, repeat=repeat, now=now)


def test_stop_requires_two_distinct_escape_presses():
    state = _ShortcutState()
    assert _key(state, 53, 1) is None
    assert _key(state, 53, 1.1, repeat=True) is None
    assert _key(state, 53, 1.15) is None
    assert _key(state, 53, 1.2, down=False) is None
    assert _key(state, 53, 1.5) == "stop"
    _key(state, 53, 1.6, down=False)
    assert _key(state, 53, 1.65) is None


def test_slow_or_interrupted_escape_pair_does_not_stop():
    state = _ShortcutState()
    assert _key(state, 53, 1) is None
    _key(state, 53, 1.25, down=False)
    assert _key(state, 53, 2) is None
    _key(state, 53, 2.1, down=False)
    assert _key(state, 14, 2.2) == "takeover"
    assert _key(state, 53, 2.3) is None


def test_voice_chord_only_fires_once_and_other_keys_only_mark_takeover():
    state = _ShortcutState()
    assert _key(state, 49, 1, "voice") == "voice"
    assert _key(state, 49, 1.05, "voice", repeat=True) is None
    assert _key(state, 49, 1.2, "voice") is None
    _key(state, 49, 1.3, down=False)
    assert _key(state, 49, 1.4, "other") == "takeover"
    assert _key(state, 12, 1.5) == "takeover"


def test_global_monitor_is_opt_in_and_denial_does_not_prompt(monkeypatch):
    calls = []
    monitor = GlobalShortcuts(lambda: None, lambda: None)
    monkeypatch.setattr(shortcuts, "_quartz", lambda: SimpleNamespace(
        CGPreflightListenEventAccess=lambda: calls.append("preflight") or False,
        CGRequestListenEventAccess=lambda: calls.append("prompt") or False,
    ))
    assert not monitor.active and calls == []
    with pytest.raises(ControlError, match="Input Monitoring"):
        monitor.start()
    monitor.stop()
    assert calls == ["preflight"]
    assert not monitor.active


def test_native_callback_is_passive_and_filters_own_events():
    received, calls = [], []
    monitor = GlobalShortcuts(lambda: received.append("voice"),
                              lambda: received.append("stop"),
                              lambda: received.append("takeover"))
    session = _Session()
    tap = object()
    source = object()
    runloop = object()
    callback = None
    enabled = False

    def make_tap(location, placement, option, mask, receive, data):
        nonlocal callback
        callback = receive
        calls.append((location, placement, option, mask, data))
        return tap

    def enable(port, value):
        nonlocal enabled
        assert port is tap
        enabled = value
        calls.append(("enable", value))

    def pump(*args):
        for kind, event in [
            (1, {10: _EVENT_TAG, 11: 49, "flags": 3}),
            (1, {11: 49, "flags": 3}),
            (1, {11: 49, "flags": 3, 12: 1}),
            (1, {11: 53}),
            (2, {11: 53}),
            (1, {11: 53}),
            (3, {}),
        ]:
            assert callback(None, kind, event, None) is None
        session.closing.set()

    q = SimpleNamespace(
        kCGEventFlagMaskControl=1, kCGEventFlagMaskAlternate=2, kCGEventFlagMaskShift=4,
        kCGEventFlagMaskCommand=8, kCGEventFlagMaskSecondaryFn=16,
        kCGEventKeyDown=1, kCGEventKeyUp=2, kCGEventLeftMouseDown=3, kCGEventRightMouseDown=4,
        kCGEventOtherMouseDown=5, kCGEventScrollWheel=6, kCGEventMouseMoved=7,
        kCGEventLeftMouseDragged=8, kCGEventRightMouseDragged=9, kCGEventOtherMouseDragged=10,
        kCGEventTapDisabledByTimeout=90, kCGEventTapDisabledByUserInput=91,
        kCGEventSourceUserData=10, kCGKeyboardEventKeycode=11, kCGKeyboardEventAutorepeat=12,
        kCGSessionEventTap=11, kCGHeadInsertEventTap=12, kCGEventTapOptionListenOnly=13,
        CGEventTapCreate=make_tap, CGEventTapEnable=enable, CGEventTapIsEnabled=lambda _: enabled,
        CGEventGetIntegerValueField=lambda event, key: event.get(key, 0),
        CGEventGetFlags=lambda event: event.get("flags", 0),
    )
    cf = SimpleNamespace(
        CFMachPortCreateRunLoopSource=lambda *args: source,
        CFRunLoopGetCurrent=lambda: runloop,
        kCFRunLoopDefaultMode="default",
        CFRunLoopAddSource=lambda *args: calls.append(("add", *args)),
        CFRunLoopRunInMode=pump,
        CFRunLoopRemoveSource=lambda *args: calls.append(("remove", *args)),
        CFMachPortInvalidate=lambda *args: calls.append(("invalidate", *args)),
    )
    monitor._listen(session, q, cf)
    assert received == ["voice", "stop", "takeover"]
    assert calls[0] == (11, 12, 13, sum(1 << kind for kind in range(1, 11)), None)
    assert calls[-3:] == [("enable", False), ("remove", runloop, source, "default"), ("invalidate", tap)]
