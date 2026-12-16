"""Tests for vayke.win.input. SendInput is replaced: nothing here posts real input."""
from __future__ import annotations

import ctypes
import threading
import time

import pytest

from vayke.core.types import CommandError, InputBackend, InputBlocked, InputEvent
from vayke.win import input as inp
from vayke.win.input import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_VIRTUALDESK,
    MOUSEEVENTF_WHEEL,
    OUR_TAG,
    SendInputBackend,
    normalize_absolute,
)

try:  # the canonical table, when the core module is there
    from vayke.core.keys import VK as _VK
except Exception:  # pragma: no cover - fallback while core.keys does not exist
    _VK = inp._FALLBACK_VK

# This PC: a 1920x1080 display to the left of a 2560x1440 primary.
VIRTUAL = (-1920, 0, 4480, 1440)
MOVE_FLAGS = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK


class Recorder:
    """Stands in for SendInput: records every call and reports full success."""

    def __init__(self) -> None:
        self.calls: list[list[dict]] = []
        self.accept: int | None = None  # None = everything; a number = that many per call

    def __call__(self, inputs) -> int:
        batch = []
        for i in inputs:
            if i.type == INPUT_MOUSE:
                batch.append(
                    {"type": "mouse", "dx": i.mi.dx, "dy": i.mi.dy, "data": i.mi.mouseData,
                     "flags": i.mi.dwFlags, "tag": i.mi.dwExtraInfo}
                )
            else:
                batch.append(
                    {"type": "key", "vk": i.ki.wVk, "scan": i.ki.wScan, "flags": i.ki.dwFlags, "tag": i.ki.dwExtraInfo}
                )
        self.calls.append(batch)
        return len(batch) if self.accept is None else min(self.accept, len(batch))

    @property
    def events(self) -> list[dict]:
        return [e for call in self.calls for e in call]


@pytest.fixture
def rec(monkeypatch) -> Recorder:
    r = Recorder()
    monkeypatch.setattr(inp, "_send_input", r)
    monkeypatch.setattr(inp, "_virtual_screen", lambda: VIRTUAL)
    monkeypatch.setattr(inp, "_scan_code", lambda vk: (vk + 1) & 0xFF)
    monkeypatch.setattr(inp, "_vk_for_char", lambda ch: None)
    monkeypatch.setattr(inp, "ensure_dpi_aware", lambda: None)
    return r


@pytest.fixture
def backend(rec) -> SendInputBackend:
    return SendInputBackend(text_pause_s=0.0)


def _pixel(norm: int, origin: int, span: int) -> int:
    """How Windows maps a normalised absolute coordinate back to a pixel."""
    return origin + (norm * span) // 65536


# --------------------------------------------------------------------------- structs and constants


def test_tag_and_struct_layout():
    assert isinstance(OUR_TAG, int) and 0 < OUR_TAG < 2**32
    assert SendInputBackend.name == "sendinput"
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(INPUT) == 40
    else:
        assert ctypes.sizeof(INPUT) == 28
    assert isinstance(SendInputBackend(), InputBackend)


@pytest.mark.parametrize("origin, span", [(-1920, 4480), (0, 1440), (0, 1920), (-3840, 7680), (0, 1), (0, 65535)])
def test_normalize_absolute_lands_on_the_exact_pixel(origin, span):
    step = max(1, span // 997)
    xs = list(range(origin, origin + span, step)) + [origin + span - 1]
    for x in xs:
        nx, _ = normalize_absolute(x, 0, origin, 0, span, 1)
        assert 0 <= nx <= 65535
        assert _pixel(nx, origin, span) == x


def test_normalize_absolute_clamps_outside_points():
    assert _pixel(normalize_absolute(-99999, 0, *VIRTUAL)[0], -1920, 4480) == -1920
    assert _pixel(normalize_absolute(99999, 0, *VIRTUAL)[0], -1920, 4480) == 2559
    assert _pixel(normalize_absolute(0, 99999, *VIRTUAL)[1], 0, 1440) == 1439


# --------------------------------------------------------------------------- mouse


def test_mouse_move_is_absolute_over_the_virtual_desktop(backend, rec):
    backend.post([InputEvent("mouse_move", x=-1000, y=500)])
    (ev,) = rec.events
    assert ev["type"] == "mouse" and ev["flags"] == MOVE_FLAGS and ev["tag"] == OUR_TAG
    assert _pixel(ev["dx"], -1920, 4480) == -1000  # a point on the negative-origin display
    assert _pixel(ev["dy"], 0, 1440) == 500
    assert backend.last_injected_pos == (-1000, 500)


def test_mouse_move_without_position_is_refused(backend, rec):
    with pytest.raises(CommandError):
        backend.post([InputEvent("mouse_move")])
    assert rec.calls == []


def test_buttons(backend, rec):
    backend.post(
        [
            InputEvent("mouse_down", x=100, y=200, button="left"),
            InputEvent("mouse_up", x=100, y=200, button="left"),
            InputEvent("mouse_down", button="right"),
            InputEvent("mouse_up", button="right"),
            InputEvent("mouse_down", button="middle"),
        ]
    )
    assert [len(c) for c in rec.calls] == [2, 2, 1, 1, 1]  # a position means "move, then press" in one call
    flags = [e["flags"] for e in rec.events]
    assert flags == [
        MOVE_FLAGS, MOUSEEVENTF_LEFTDOWN, MOVE_FLAGS, MOUSEEVENTF_LEFTUP,
        MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_MIDDLEDOWN,
    ]
    assert all(e["tag"] == OUR_TAG for e in rec.events)
    assert backend.held() == ((), ("middle",))
    with pytest.raises(CommandError):
        backend.post([InputEvent("mouse_down", button="thumb")])


def test_scroll_sign_convention(backend, rec):
    down = 0x100000000 - 120  # -120 as a DWORD
    backend.post([InputEvent("scroll", dy=3)])
    assert [(e["flags"], e["data"]) for e in rec.events] == [(MOUSEEVENTF_WHEEL, down)] * 3  # dy > 0 scrolls DOWN
    rec.calls.clear()
    backend.post([InputEvent("scroll", dy=-2)])
    assert [(e["flags"], e["data"]) for e in rec.events] == [(MOUSEEVENTF_WHEEL, 120)] * 2
    rec.calls.clear()
    backend.post([InputEvent("scroll", dx=2)])
    assert [(e["flags"], e["data"]) for e in rec.events] == [(MOUSEEVENTF_HWHEEL, 120)] * 2  # dx > 0 scrolls RIGHT
    rec.calls.clear()
    backend.post([InputEvent("scroll", dx=-1, x=10, y=20)])
    assert [(e["flags"], e["data"]) for e in rec.events] == [(MOVE_FLAGS, 0), (MOUSEEVENTF_HWHEEL, down)]
    assert backend.last_injected_pos == (10, 20)
    rec.calls.clear()
    backend.post([InputEvent("scroll", dy=10**6)])
    assert len(rec.events) == inp.MAX_NOTCHES  # a runaway amount is capped


# --------------------------------------------------------------------------- keys


def test_keys_use_virtual_key_scan_code_and_extended_flag(backend, rec):
    backend.post(
        [
            InputEvent("key_down", key="a"), InputEvent("key_up", key="a"),
            InputEvent("key_down", key="left"), InputEvent("key_up", key="left"),
            InputEvent("key_down", key="delete"), InputEvent("key_up", key="delete"),
            InputEvent("key_down", key="win"), InputEvent("key_up", key="win"),
            InputEvent("key_down", key="enter"), InputEvent("key_up", key="enter"),
        ]
    )
    evs = rec.events
    assert all(e["type"] == "key" and e["tag"] == OUR_TAG for e in evs)
    assert [e["vk"] for e in evs] == [0x41, 0x41, 0x25, 0x25, 0x2E, 0x2E, 0x5B, 0x5B, 0x0D, 0x0D]
    assert all(e["scan"] == (e["vk"] + 1) & 0xFF for e in evs)
    assert [e["flags"] for e in evs] == [
        0, KEYEVENTF_KEYUP,
        KEYEVENTF_EXTENDEDKEY, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP,
        KEYEVENTF_EXTENDEDKEY, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP,
        KEYEVENTF_EXTENDEDKEY, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP,
        0, KEYEVENTF_KEYUP,
    ]
    assert backend.held() == ((), ())


@pytest.mark.parametrize("name", ["ctrl", "shift", "alt", "win", "escape", "tab", "space", "backspace", "f5", "up", "7"])
def test_key_table_matches_core_keys(name):
    vk, _extended = inp.key_to_vk(name)
    assert vk == _VK[name]


def test_key_aliases_and_unknown_keys(backend, rec):
    assert inp.key_to_vk("esc")[0] == 0x1B
    assert inp.key_to_vk("A")[0] == 0x41
    assert inp.key_to_vk("pageup") == (0x21, True)
    assert inp.key_to_vk("a")[1] is False
    with pytest.raises(CommandError):
        backend.post([InputEvent("key_down", key="definitely-not-a-key")])
    with pytest.raises(CommandError):
        backend.post([InputEvent("teleport")])
    assert rec.calls == []


def test_split_combo():
    assert inp.split_combo("Ctrl+Shift+T") == ("ctrl", "shift", "t")
    assert inp.split_combo("ctrl+win") == ("ctrl", "win")
    assert inp.split_combo("f9") == ("f9",)


# --------------------------------------------------------------------------- text


def test_text_is_sent_as_unicode_packets(backend, rec):
    backend.post([InputEvent("text", text="hé")])
    evs = rec.events
    assert [(e["vk"], e["scan"], e["flags"]) for e in evs] == [
        (0, ord("h"), KEYEVENTF_UNICODE), (0, ord("h"), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
        (0, ord("é"), KEYEVENTF_UNICODE), (0, ord("é"), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
    ]
    assert all(e["tag"] == OUR_TAG for e in evs)


def test_text_surrogate_pairs(backend, rec):
    backend.post([InputEvent("text", text="\U0001F600")])
    assert [e["scan"] for e in rec.events] == [0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert all(e["flags"] & KEYEVENTF_UNICODE for e in rec.events)


def test_text_newline_and_tab_become_real_keys(backend, rec):
    backend.post([InputEvent("text", text="a\nb\tc\r\nd")])
    summary = [("vk", e["vk"]) if e["vk"] else ("u", chr(e["scan"])) for e in rec.events if not e["flags"] & KEYEVENTF_KEYUP]
    assert summary == [("u", "a"), ("vk", 0x0D), ("u", "b"), ("vk", 0x09), ("u", "c"), ("vk", 0x0D), ("u", "d")]
    enter_events = [e for e in rec.events if e["vk"] == 0x0D]
    assert [e["flags"] for e in enter_events] == [0, KEYEVENTF_KEYUP, 0, KEYEVENTF_KEYUP]


def test_text_is_paced_in_chunks(rec, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(inp.time, "sleep", lambda s: sleeps.append(s))
    backend = SendInputBackend(text_chunk=4, text_pause_s=0.005)
    backend.post([InputEvent("text", text="abcdefghij")])
    assert [len(c) for c in rec.calls] == [8, 8, 4]  # 4 characters (down + up) per SendInput call
    assert sleeps == [0.005, 0.005, 0.005]
    assert "".join(chr(e["scan"]) for e in rec.events if not e["flags"] & KEYEVENTF_KEYUP) == "abcdefghij"


def test_empty_text_sends_nothing(backend, rec):
    backend.post([InputEvent("text", text="")])
    assert rec.calls == []


# --------------------------------------------------------------------------- sleep, state, failure


def test_sleep_blocks(backend, rec):
    t0 = time.monotonic()
    backend.post([InputEvent("sleep", ms=60)])
    assert 0.05 <= time.monotonic() - t0 < 1.0
    assert rec.calls == []


def test_release_all_releases_what_is_held(backend, rec):
    backend.post(
        [
            InputEvent("key_down", key="ctrl"),
            InputEvent("key_down", key="shift"),
            InputEvent("key_down", key="left"),
            InputEvent("key_up", key="shift"),
            InputEvent("mouse_down", x=5, y=5, button="left"),
            InputEvent("mouse_down", button="right"),
            InputEvent("mouse_up", button="right"),
        ]
    )
    assert backend.held() == (("ctrl", "left"), ("left",))
    rec.calls.clear()
    backend.release_all()
    assert len(rec.calls) == 1
    evs = rec.events
    assert (evs[0]["type"], evs[0]["flags"]) == ("mouse", MOUSEEVENTF_LEFTUP)
    assert [(e["vk"], e["flags"]) for e in evs[1:]] == [
        (0x25, KEYEVENTF_KEYUP | KEYEVENTF_EXTENDEDKEY),
        (_VK["ctrl"], KEYEVENTF_KEYUP),
    ]
    assert all(e["tag"] == OUR_TAG for e in evs)
    assert backend.held() == ((), ())
    rec.calls.clear()
    backend.release_all()
    assert rec.calls == []  # nothing held, nothing sent


def test_short_send_raises_input_blocked(backend, rec):
    rec.accept = 0
    with pytest.raises(InputBlocked) as err:
        backend.post([InputEvent("mouse_down", x=1, y=1)])
    assert "administrator" in str(err.value)
    assert "0 of 2" in str(err.value)
    rec.accept = None
    rec.calls.clear()
    backend.release_all()  # the button may be half-pressed: it is still released
    assert [e["flags"] for e in rec.events] == [MOUSEEVENTF_LEFTUP]


def test_release_all_never_raises(backend, rec):
    backend.post([InputEvent("key_down", key="a")])
    rec.accept = 0
    backend.release_all()
    assert backend.held() == ((), ())


def test_release_all_interrupts_a_running_post(backend, rec):
    started = threading.Event()
    finished = threading.Event()

    def work():
        started.set()
        backend.post([InputEvent("key_down", key="shift"), InputEvent("sleep", ms=10_000), InputEvent("text", text="never")])
        finished.set()

    t = threading.Thread(target=work, daemon=True)
    t.start()
    started.wait(2)
    time.sleep(0.1)
    t0 = time.monotonic()
    backend.release_all()
    assert finished.wait(2.0), "post() kept running after release_all()"
    assert time.monotonic() - t0 < 1.0
    unicode_events = [e for e in rec.events if e["type"] == "key" and e["flags"] & KEYEVENTF_UNICODE]
    assert unicode_events == []  # the text after the sleep was never typed
    shift_events = [e["flags"] for e in rec.events if e["type"] == "key" and e["vk"] == _VK["shift"]]
    assert shift_events == [0, KEYEVENTF_KEYUP]  # pressed by post(), released by release_all()
    # The backend is usable again afterwards.
    rec.calls.clear()
    backend.post([InputEvent("key_down", key="a"), InputEvent("key_up", key="a")])
    assert len(rec.events) == 2


def test_usage_entry_point_does_nothing_without_the_flag(rec, capsys):
    assert inp._main([]) == 64
    assert inp._main(["--help"]) == 64
    assert rec.calls == []
    assert "--selftest" in capsys.readouterr().out
