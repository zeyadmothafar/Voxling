"""Windows' change signals (WinEvents) for settling: the counter logic anywhere, the hooks on Windows
against the Win32 fixture window (shown without activation, driven only through UI Automation)."""
from __future__ import annotations

import sys
import time

import pytest

from voxling.win import events
from voxling.win.events import (
    EVENT_OBJECT_NAMECHANGE,
    EVENT_SYSTEM_FOREGROUND,
    OBJID_CARET,
    OBJID_CURSOR,
    ChangeWatcher,
)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="window events need Windows")


def test_marks_count_what_happened_after_them_and_ignore_caret_and_pointer():
    now = [100.0]
    w = ChangeWatcher(clock=lambda: now[0])
    mark = w.mark()
    assert w.since(mark).count == 0
    w._callback(None, EVENT_OBJECT_NAMECHANGE, 0, 0, 0, 0, 0)
    now[0] = 100.5
    w._callback(None, EVENT_SYSTEM_FOREGROUND, 0, 0, 0, 0, 0)
    w._callback(None, EVENT_OBJECT_NAMECHANGE, 0, OBJID_CARET, 0, 0, 0)
    w._callback(None, EVENT_OBJECT_NAMECHANGE, 0, OBJID_CURSOR, 0, 0, 0)
    got = w.since(mark)
    assert (got.count, got.foreground, got.last) == (2, 1, 100.5)
    later = w.mark()
    assert w.since(later).count == 0


def test_the_callback_never_raises_into_windows():
    w = ChangeWatcher(clock=lambda: 1 / 0)
    w._callback(None, EVENT_OBJECT_NAMECHANGE, 0, 0, 0, 0, 0)  # must not raise


def test_off_windows_it_does_not_start(monkeypatch):
    monkeypatch.setattr(events.sys, "platform", "linux")
    w = ChangeWatcher()
    assert w.start() is False and "Windows" in w.error and not w.running
    w.watch(1234)  # harmless
    w.stop()
    assert events.shared_watcher() is None


@windows_only
def test_the_hook_thread_is_a_daemon_and_stops_cleanly():
    w = ChangeWatcher()
    assert w.start(), w.error
    assert w.start()  # idempotent
    thread = w._thread
    assert thread is not None and thread.daemon and thread.name == "voxling-winevents"
    w.stop()
    assert not thread.is_alive() and not w.running
    assert w.start(), w.error  # it can start again
    w.stop()


@windows_only
@pytest.mark.desktop
def test_events_from_the_watched_app_are_counted(tmp_path):
    from tests.test_win_uia import TOOK_FOREGROUND, FixtureApp, check_foreground, find
    from voxling.core.types import Frame
    from voxling.win import uia
    from voxling.win.uia import UIAElements

    w32 = uia._w32()
    w32.dpi_aware_process()
    width, height = w32._GetSystemMetrics(0), w32._GetSystemMetrics(1)
    frame = Frame(jpeg=b"", width=1280, height=max(1, int(height * 1280 / max(width, 1))),
                  region=(0, 0, width, height))
    app = FixtureApp(tmp_path, lifetime=40.0, slot=5, win32=True)
    ui = UIAElements()
    w = ChangeWatcher()
    try:
        assert w.start(), w.error
        pid = int(app.state()["pid"])
        w.watch(pid)
        deadline = time.monotonic() + 2.0
        while w.watching != pid and time.monotonic() < deadline:
            time.sleep(0.01)
        assert w.watching == pid
        table = ui.snapshot(frame, app.hwnd)
        search = find(table, "button", "Search")
        mark = w.mark()
        assert ui.act(search, "invoke").ok
        app.wait(lambda s: s.get("search_clicks") == 1)
        deadline = time.monotonic() + 2.0
        while not w.since(mark).count and time.monotonic() < deadline:
            time.sleep(0.01)
        got = w.since(mark)
        assert got.count >= 1 and got.last > 0  # the result label was renamed
        check_foreground()
        assert not TOOK_FOREGROUND, "the fixture window took the foreground"
        w.watch(0)
        deadline = time.monotonic() + 2.0
        while w.watching and time.monotonic() < deadline:
            time.sleep(0.01)
        assert w.watching == 0
    finally:
        w.stop()
        ui.close()
        app.close()
