"""Low-level keyboard and mouse hooks: the kill switch, takeover detection and hotkeys.

One dedicated thread installs ``WH_KEYBOARD_LL`` and ``WH_MOUSE_LL`` and pumps
messages. The hook procedures only read the event, step a few small state
machines and queue the result; the user's callbacks run on a separate
dispatcher thread, so a slow callback can never make Windows drop the hooks.

Events that carry ``OUR_TAG`` (Voxling's own ``SendInput`` events) are never
treated as the user's.
"""
from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

from voxling.win import input as _input
from voxling.win.input import KEYEVENTF_KEYUP, OUR_TAG, key_input, still_move_input

log = logging.getLogger("voxling.hooks")

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0

WM_QUIT = 0x0012
WM_TIMER = 0x0113
WM_APP = 0x8000
WM_REINSTALL = WM_APP + 1

WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E
_BUTTON_DOWN_MSGS = frozenset({0x0201, 0x0204, 0x0207, 0x020B})  # left, right, middle, x

LLKHF_UP = 0x80

VK_ESCAPE = 0x1B
SWALLOWED_QUIET_S = 1.5  # longer than any key-repeat delay: a swallowed key this quiet is not held
VK_MASK = 0xE8  # unassigned key: pressing it stops Win/Alt from opening the Start menu or a menu bar

# Low-level hooks report left/right keys; the generic codes are here for completeness.
_MOD_OF_VK: dict[int, str] = {
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x5B: "win", 0x5C: "win",
}

USER_KINDS = ("key", "mouse_button", "wheel", "mouse_move")

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


# --------------------------------------------------------------------------- pure state machines


class EscapeTwice:
    """Fires when Esc is pressed twice within ``window_s``. Auto-repeat does not count."""

    _STUCK_S = 1.5  # longer than any key-repeat delay: the key-up was lost, so start over

    def __init__(self, window_s: float = 1.0) -> None:
        self.window_s = window_s
        self._down = False
        self._first: float | None = None  # time of the first press of a pair
        self._seen = 0.0  # time of the newest key-down event, repeats included

    def key_down(self, t: float) -> bool:
        if self._down and t - self._seen < self._STUCK_S:
            self._seen = t
            return False  # still held: auto-repeat
        self._down = True
        self._seen = t
        if self._first is not None and t - self._first <= self.window_s:
            self._first = None
            return True
        self._first = t
        return False

    def key_up(self) -> None:
        self._down = False


class Throttle:
    """At most one event per ``interval_s`` for each kind."""

    def __init__(self, interval_s: float = 0.1) -> None:
        self.interval_s = interval_s
        self._last: dict[str, float] = {}

    def allow(self, kind: str, t: float) -> bool:
        last = self._last.get(kind)
        if last is not None and t - last < self.interval_s:
            return False
        self._last[kind] = t
        return True


class PointerGuard:
    """Decides whether a pointer move is the user taking over.

    A move counts only when it ends more than ``tolerance_px`` from the anchor:
    the place Voxling last put the pointer, or the place the pointer last rested.
    """

    def __init__(self, tolerance_px: int = 6, rest_s: float = 0.4) -> None:
        self.tolerance_px = max(0, int(tolerance_px))
        self.rest_s = rest_s
        self._anchor: tuple[int, int] | None = None
        self._last: tuple[int, int] | None = None
        self._last_t = 0.0

    def ours(self, x: int, y: int, t: float | None = None) -> None:
        """Voxling put the pointer here."""
        self._anchor = self._last = (x, y)
        if t is not None:
            self._last_t = t

    def user_move(self, x: int, y: int, t: float) -> bool:
        if self._anchor is None or self._last is None:
            self._anchor = self._last = (x, y)
            self._last_t = t
            return False
        if t - self._last_t >= self.rest_s:
            self._anchor = self._last  # the pointer rested there
        self._last, self._last_t = (x, y), t
        ax, ay = self._anchor
        if max(abs(x - ax), abs(y - ay)) > self.tolerance_px:
            self._anchor = (x, y)
            return True
        return False


@dataclass(frozen=True)
class Hotkey:
    """A parsed hotkey. ``trigger_vk`` is None for a modifier-only chord such as ctrl+win."""

    mods: frozenset[str]
    trigger_vk: int | None = None
    text: str = ""

    @property
    def needs_mask(self) -> bool:
        return "win" in self.mods or "alt" in self.mods


def parse_hotkey(text: str | None) -> Hotkey | None:
    """'ctrl+win', 'ctrl+alt+space', 'f9' -> Hotkey. Empty text means "no hotkey"."""
    if not text or not text.strip():
        return None
    try:
        names = _input.split_combo(text)
    except Exception as exc:
        raise ValueError(f'"{text}" is not a valid hotkey: {exc}') from None
    mods: set[str] = set()
    triggers: list[int] = []
    for name in names:
        try:
            vk = _input.key_to_vk(name)[0]
        except Exception:
            raise ValueError(f'"{text}" is not a valid hotkey: unknown key "{name}".') from None
        if vk in _MOD_OF_VK:
            mods.add(_MOD_OF_VK[vk])  # left/right variants count as the plain modifier
        else:
            triggers.append(vk)
    if len(triggers) > 1:
        raise ValueError(f'"{text}" is not a valid hotkey: use modifiers plus at most one other key.')
    if not mods and not triggers:
        raise ValueError(f'"{text}" is not a valid hotkey.')
    return Hotkey(mods=frozenset(mods), trigger_vk=triggers[0] if triggers else None, text="+".join(names))


@dataclass(frozen=True)
class KeyOutcome:
    swallow: bool = False  # do not pass the key on to the foreground app
    actions: tuple[str, ...] = ()  # talk_down | talk_up | panel | mask
    counts: bool = False  # a key press that is real user activity


class ChordTracker:
    """Tracks what the user physically holds and resolves the talk and panel hotkeys."""

    def __init__(self, talk: Hotkey | None = None, panel: Hotkey | None = None) -> None:
        self.talk = talk
        self.panel = panel
        self.talk_active = False
        self._held: set[int] = set()  # keys the user holds (not the swallowed ones)
        self._swallowed: dict[int, str] = {}  # trigger keys being kept from the app -> "talk" | "panel"
        self._swallowed_at: dict[int, float] = {}  # when each was last seen going down (auto-repeat included)

    def configure(self, talk: Hotkey | None, panel: Hotkey | None) -> tuple[str, ...]:
        """Swap the hotkeys. Ends an active talk hold."""
        actions = self._end_talk()
        self.talk, self.panel = talk, panel
        return actions

    def reset(self) -> tuple[str, ...]:
        """Forget everything held (the hooks stopped watching). Ends an active talk hold."""
        actions = self._end_talk()
        self._held.clear()
        self._swallowed.clear()
        self._swallowed_at.clear()
        return actions

    def held_modifiers(self) -> frozenset[str]:
        return frozenset(_MOD_OF_VK[vk] for vk in self._held if vk in _MOD_OF_VK)

    def held_keys(self) -> frozenset[int]:
        return frozenset(self._held)

    def swallowed_keys(self) -> frozenset[int]:
        """Hotkey trigger keys held down and kept from the app."""
        return frozenset(self._swallowed)

    def quiet_swallowed(self, now: float, quiet_s: float = SWALLOWED_QUIET_S) -> frozenset[int]:
        """Swallowed trigger keys not seen going down for ``quiet_s``.

        A key really held keeps auto-repeating, so a quiet one may have lost its key-up. (Windows'
        own key state is no proof here: a key the hook swallows may never show as down there.)
        """
        return frozenset(vk for vk in self._swallowed if now - self._swallowed_at.get(vk, now) >= quiet_s)

    def drop(self, vk: int) -> tuple[str, ...]:
        """A held key turned out to be up (its key-up never arrived)."""
        role = self._swallowed.pop(vk, None)
        self._swallowed_at.pop(vk, None)
        if role is not None:
            # Otherwise its next press would be taken for auto-repeat and kept from the app, and a
            # talk hold started by it would never end.
            return self._end_talk() if role == "talk" else ()
        if vk not in self._held:
            return ()
        self._held.discard(vk)
        if self.talk_active and self.talk is not None and self.held_modifiers() != self.talk.mods:
            return self._end_talk()
        return ()

    def key(self, vk: int, down: bool, t: float | None = None) -> KeyOutcome:
        if down:
            out = self._down(vk)
            if vk in self._swallowed:
                self._swallowed_at[vk] = time.monotonic() if t is None else t
            return out
        return self._up(vk)

    # ---- internals

    def _end_talk(self) -> tuple[str, ...]:
        if self.talk_active:
            self.talk_active = False
            return ("talk_up",)
        return ()

    def _hotkey_mods(self) -> frozenset[str]:
        mods: frozenset[str] = frozenset()
        for hk in (self.talk, self.panel):
            if hk is not None:
                mods |= hk.mods
        return mods

    def _down(self, vk: int) -> KeyOutcome:
        if vk in self._swallowed:
            return KeyOutcome(swallow=True)  # auto-repeat of a swallowed trigger
        first = vk not in self._held
        mod = _MOD_OF_VK.get(vk)
        talk, panel = self.talk, self.panel

        if mod is None:
            if first:
                mods = self.held_modifiers()
                if talk is not None and talk.trigger_vk == vk and mods == talk.mods and not self.talk_active:
                    self._swallowed[vk] = "talk"
                    self.talk_active = True
                    return KeyOutcome(True, ("talk_down", "mask") if talk.needs_mask else ("talk_down",))
                if panel is not None and panel.trigger_vk == vk and mods == panel.mods:
                    self._swallowed[vk] = "panel"
                    return KeyOutcome(True, ("panel", "mask") if panel.needs_mask else ("panel",))
            self._held.add(vk)
            # Another key joined a modifier-only chord: the user meant a different shortcut.
            actions = self._end_talk() if (talk is not None and talk.trigger_vk is None) else ()
            return KeyOutcome(False, actions, counts=True)

        self._held.add(vk)
        actions: tuple[str, ...] = ()
        if first and talk is not None:
            mods = self.held_modifiers()
            if self.talk_active:
                if mods != talk.mods:
                    actions = self._end_talk()
            elif talk.trigger_vk is None and mods == talk.mods and not self._has_other_keys():
                self.talk_active = True
                actions = ("talk_down", "mask") if talk.needs_mask else ("talk_down",)
        return KeyOutcome(False, actions, counts=mod not in self._hotkey_mods())

    def _up(self, vk: int) -> KeyOutcome:
        role = self._swallowed.pop(vk, None)
        self._swallowed_at.pop(vk, None)
        if role is not None:
            return KeyOutcome(True, self._end_talk() if role == "talk" else ())
        self._held.discard(vk)
        if self.talk_active and self.talk is not None and vk in _MOD_OF_VK:
            if self.held_modifiers() != self.talk.mods:
                return KeyOutcome(False, self._end_talk())
        return KeyOutcome()

    def _has_other_keys(self) -> bool:
        return bool(self._swallowed) or any(vk not in _MOD_OF_VK for vk in self._held)


class HookCore:
    """Everything the hooks decide, with no Windows in it.

    Feed it raw events; it answers with action names: ``escape_twice``,
    ``talk_down``, ``talk_up``, ``panel``, ``mask``, ``probe``, ``probe_key``
    and ``user:<kind>``.
    """

    def __init__(self, talk: Hotkey | None, panel: Hotkey | None, pointer_tolerance_px: int = 6) -> None:
        self.escape = EscapeTwice(1.0)
        self.throttle = Throttle(0.1)
        self.pointer = PointerGuard(pointer_tolerance_px)
        self.chords = ChordTracker(talk, panel)

    def key_event(self, vk: int, down: bool, tagged: bool, t: float) -> tuple[bool, tuple[str, ...]]:
        """-> (swallow the key, actions)."""
        if tagged:
            # Voxling's own key. The mask key doubles as the keyboard-hook probe.
            return False, (("probe_key",) if vk == VK_MASK and down else ())
        actions: list[str] = []
        if vk == VK_ESCAPE:
            if down:
                if self.escape.key_down(t):
                    actions.append("escape_twice")
            else:
                self.escape.key_up()
        out = self.chords.key(vk, down, t)
        actions.extend(out.actions)
        if out.counts and vk != VK_ESCAPE and self.throttle.allow("key", t):
            actions.append("user:key")
        return out.swallow, tuple(actions)

    def mouse_event(self, kind: str, x: int, y: int, tagged: bool, t: float) -> tuple[str, ...]:
        """``kind`` is move | button | wheel."""
        if tagged:
            if kind == "move":
                self.pointer.ours(x, y, t)
                return ("probe",)
            return ()
        if kind == "move":
            if self.pointer.user_move(x, y, t) and self.throttle.allow("mouse_move", t):
                return ("user:mouse_move",)
            return ()
        name = "mouse_button" if kind == "button" else "wheel"
        return (f"user:{name}",) if self.throttle.allow(name, t) else ()


# --------------------------------------------------------------------------- dispatcher


class _Dispatcher:
    """Runs callbacks in order on its own thread, so the hook thread never waits."""

    def __init__(self, name: str) -> None:
        self._queue: "queue.SimpleQueue[Callable[[], None] | None]" = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def submit(self, fn: Callable[[], None]) -> None:
        self._queue.put(fn)

    def stop(self) -> None:
        self._queue.put(None)
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while True:
            fn = self._queue.get()
            if fn is None:
                return
            try:
                fn()
            except Exception:
                log.exception("an input-monitor callback failed")


# --------------------------------------------------------------------------- Win32


_libs: tuple | None = None
_HOOKPROC = None


def _api():
    """(user32, kernel32) with prototypes set. Windows only."""
    global _libs, _HOOKPROC
    if sys.platform != "win32":
        raise OSError("The input hooks need Windows.")
    if _libs is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        _HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        u.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        u.SetWindowsHookExW.restype = wintypes.HANDLE
        u.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        u.UnhookWindowsHookEx.restype = wintypes.BOOL
        u.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        u.CallNextHookEx.restype = LRESULT
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        u.PeekMessageW.restype = wintypes.BOOL
        u.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.PostThreadMessageW.restype = wintypes.BOOL
        u.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        u.SetTimer.restype = ctypes.c_size_t
        u.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        u.KillTimer.restype = wintypes.BOOL
        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short
        k.GetCurrentThreadId.argtypes = []
        k.GetCurrentThreadId.restype = wintypes.DWORD
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = wintypes.HMODULE
        _libs = (u, k)
    return _libs


def _inject(inputs) -> int:
    """SendInput for the monitor's own tagged events (the probe and the mask key)."""
    return _input._send_input(inputs)


# --------------------------------------------------------------------------- the monitor


class InputMonitor:
    """Watches the real keyboard and mouse.

    Callbacks run on a dispatcher thread (never the UI thread, never the hook
    thread). ``on_user_input`` gets one of ``key``, ``mouse_button``, ``wheel``
    or ``mouse_move``.
    """

    def __init__(
        self,
        *,
        on_escape_twice: Callable[[], None],
        on_user_input: Callable[[str], None],
        on_talk_down: Callable[[], None],
        on_talk_up: Callable[[], None],
        on_panel: Callable[[], None] | None = None,
        talk_hotkey: str = "ctrl+win",
        panel_hotkey: str = "ctrl+alt+space",
        pointer_tolerance_px: int = 6,
    ) -> None:
        self._on_escape_twice = on_escape_twice
        self._on_user_input = on_user_input
        self._on_talk_down = on_talk_down
        self._on_talk_up = on_talk_up
        self._on_panel = on_panel
        #: "" or why the hooks are not running.
        self.error: str = ""
        #: "" or why a hotkey passed to the constructor was ignored. A bad hotkey
        #: must not take the kill switch down with it, so it is only switched off.
        self.hotkey_error: str = ""
        parsed: list[Hotkey | None] = []
        for text in (talk_hotkey, panel_hotkey):
            try:
                parsed.append(parse_hotkey(text))
            except ValueError as exc:
                parsed.append(None)
                self.hotkey_error = str(exc)
                log.warning("ignoring hotkey: %s", exc)
        self._core = HookCore(parsed[0], parsed[1], pointer_tolerance_px)
        self._lock = threading.Lock()  # guards _core; held only for a few field updates
        self._life_lock = threading.RLock()  # start / stop / reinstall / probe
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._reinstalled = threading.Event()
        self._probe_seen = threading.Event()
        self._probe_key_seen = threading.Event()
        self._h_keyboard: int | None = None
        self._h_mouse: int | None = None
        self._kb_proc = None  # ctypes callbacks, kept alive while hooked
        self._mouse_proc = None
        self._events: _Dispatcher | None = None
        self._urgent: _Dispatcher | None = None  # Esc-twice gets its own thread: it must never queue behind anything
        self._masker: _Dispatcher | None = None  # presses the mask key: SendInput never runs inside the hook
        self._want_running = False
        self._suspect: set[int] = set()  # held keys Windows reported as up on the last timer tick

    # ---- lifecycle

    def start(self) -> None:
        """Install the hooks. On failure ``healthy()`` is False and ``error`` says why."""
        with self._life_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._want_running = True
            self.error = ""
            if sys.platform != "win32":
                self.error = "The keyboard and mouse hooks need Windows."
                return
            if self._events is None:
                self._events = _Dispatcher("voxling-hooks-dispatch")
                self._urgent = _Dispatcher("voxling-hooks-escape")
                self._masker = _Dispatcher("voxling-hooks-mask")
            self._ready.clear()
            self._thread = threading.Thread(target=self._run, name="voxling-hooks", daemon=True)
            self._thread.start()
            if not self._ready.wait(3.0):
                self.error = "The keyboard and mouse hooks did not start in time."
            if self.error:
                log.warning("input hooks not running: %s", self.error)

    def stop(self) -> None:
        """Remove the hooks and stop the threads."""
        with self._life_lock:
            self._want_running = False
            thread, tid = self._thread, self._thread_id
            if thread is not None and thread.is_alive() and tid:
                _api()[0].PostThreadMessageW(tid, WM_QUIT, 0, 0)
                if thread is not threading.current_thread():
                    thread.join(timeout=3.0)
            self._thread = None
            with self._lock:
                actions = self._core.chords.reset()
                self._suspect.clear()
            self._run_actions(actions)  # a talk hold in progress ends with on_talk_up
            events, urgent, masker = self._events, self._urgent, self._masker
            self._events = self._urgent = self._masker = None
            for d in (events, urgent, masker):
                if d is not None:
                    d.stop()

    def healthy(self) -> bool:
        """True while the hook thread is alive and both hooks are installed."""
        thread = self._thread
        return bool(thread is not None and thread.is_alive() and self._h_keyboard and self._h_mouse)

    # ---- configuration and state

    def set_hotkeys(self, talk_hotkey: str, panel_hotkey: str) -> None:
        """Change the hotkeys (works while running). Raises ValueError for a bad hotkey."""
        talk, panel = parse_hotkey(talk_hotkey), parse_hotkey(panel_hotkey)
        with self._lock:
            actions = self._core.chords.configure(talk, panel)
        self.hotkey_error = ""
        self._run_actions(actions)

    def held_modifiers(self) -> frozenset[str]:
        """Modifiers the user is physically holding (Voxling's own key events are not counted)."""
        with self._lock:
            return self._core.chords.held_modifiers()

    def note_pointer(self, x: int, y: int) -> None:
        """Tell the monitor where Voxling put the pointer (it also learns this from tagged moves)."""
        with self._lock:
            self._core.pointer.ours(int(x), int(y), time.monotonic())

    # ---- the kill-switch check

    def probe(self, timeout: float = 0.25, *, keyboard: bool = False) -> bool:
        """Prove the hooks are alive, right before Voxling sends real input.

        Injects one tagged zero-distance mouse move (an absolute move to where
        the pointer already is) and waits for the mouse hook to see it. With
        ``keyboard=True`` it also taps the tagged, meaningless mask key and
        waits for the keyboard hook, which is the one Esc-twice depends on.

        Windows can remove a low-level hook without telling anyone. If the
        probe fails, the hooks are reinstalled once and probed again.
        """
        with self._life_lock:
            if self._probe_once(timeout, keyboard):
                return True
            if not self._want_running:
                return False
            log.warning("input hook probe failed; reinstalling the hooks")
            if not self._reinstall():
                return False
            ok = self._probe_once(timeout, keyboard)
            if not ok and not self.error:
                self.error = "The keyboard and mouse hooks are installed but are not receiving events."
            elif ok:
                self.error = ""
            return ok

    def _probe_once(self, timeout: float, keyboard: bool = False) -> bool:
        if not self.healthy():
            return False
        timeout = max(0.01, timeout)
        self._probe_seen.clear()
        self._probe_key_seen.clear()
        try:
            move = still_move_input()
            if move is None or _inject([move]) != 1:
                return False  # no pointer to read or input refused: the secure desktop is showing
            if keyboard and _inject([key_input(vk=VK_MASK), key_input(vk=VK_MASK, flags=KEYEVENTF_KEYUP)]) != 2:
                return False
        except Exception:
            return False
        if not self._probe_seen.wait(timeout):
            return False
        return not keyboard or self._probe_key_seen.wait(timeout)

    def _reinstall(self) -> bool:
        thread, tid = self._thread, self._thread_id
        if thread is None or not thread.is_alive() or not tid:
            self._thread = None
            self.start()
            return self.healthy()
        self._reinstalled.clear()
        if not _api()[0].PostThreadMessageW(tid, WM_REINSTALL, 0, 0):
            return False
        return self._reinstalled.wait(2.0) and self.healthy()

    # ---- hook thread

    def _run(self) -> None:
        user32 = None
        timer = 0
        try:
            from voxling.win.dpi import ensure_dpi_aware

            ensure_dpi_aware()  # hook coordinates are physical pixels either way; keep the thread consistent
            user32, kernel32 = _api()
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create this thread's message queue
            self._thread_id = int(kernel32.GetCurrentThreadId())
            self._kb_proc = _HOOKPROC(self._keyboard_proc)
            self._mouse_proc = _HOOKPROC(self._mouse_hook_proc)
            installed = self._install(user32, kernel32)
            self._ready.set()
            if not installed:
                return
            timer = user32.SetTimer(None, 0, 1000, None)
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_TIMER:
                    self._resync(user32)
                elif msg.message == WM_REINSTALL:
                    self._uninstall(user32)
                    self._install(user32, kernel32)
                    self._reinstalled.set()
        except Exception as exc:  # pragma: no cover - defensive
            self.error = f"The keyboard and mouse hooks stopped: {exc}"
            log.exception("hook thread failed")
        finally:
            if user32 is not None:
                if timer:
                    user32.KillTimer(None, timer)
                self._uninstall(user32)
            self._thread_id = None
            self._ready.set()
            self._reinstalled.set()

    def _install(self, user32, kernel32) -> bool:
        hmod = kernel32.GetModuleHandleW(None)
        h_kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, hmod, 0)
        if not h_kb:
            self.error = f"Windows would not install the keyboard hook (error {ctypes.get_last_error()})."
            return False
        h_mouse = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, hmod, 0)
        if not h_mouse:
            err = ctypes.get_last_error()
            user32.UnhookWindowsHookEx(h_kb)
            self.error = f"Windows would not install the mouse hook (error {err})."
            return False
        self._h_keyboard, self._h_mouse = h_kb, h_mouse
        self.error = ""
        return True

    def _uninstall(self, user32) -> None:
        h_kb, h_mouse = self._h_keyboard, self._h_mouse
        self._h_keyboard = self._h_mouse = None
        for handle in (h_kb, h_mouse):
            if handle:
                user32.UnhookWindowsHookEx(handle)

    def _resync(self, user32) -> None:
        """Forget keys whose key-up never reached the hook (lock screen, UAC prompt).

        A key is dropped only after Windows reports it up on two timer ticks
        in a row: the hook sees a key-down a moment before the system key
        state changes, so a single reading can be wrong.
        """
        actions: tuple[str, ...] = ()
        with self._lock:
            chords = self._core.chords
            up_now = {vk for vk in chords.held_keys() if not (user32.GetAsyncKeyState(vk) & 0x8000)}
            # A swallowed trigger's key-up can be lost too; it is judged by its auto-repeat instead.
            up_now |= {vk for vk in chords.quiet_swallowed(time.monotonic())
                       if not (user32.GetAsyncKeyState(vk) & 0x8000)}
            for vk in up_now & self._suspect:
                actions += self._core.chords.drop(vk)
            self._suspect = up_now - self._suspect
        self._run_actions(actions)

    # The two hook procedures. Keep them tiny: Windows drops slow low-level hooks.

    def _keyboard_proc(self, n_code, w_param, l_param):
        swallow = False
        try:
            if n_code == HC_ACTION:
                info = KBDLLHOOKSTRUCT.from_address(l_param)
                with self._lock:
                    swallow, actions = self._core.key_event(
                        int(info.vkCode), not (info.flags & LLKHF_UP), info.dwExtraInfo == OUR_TAG, time.monotonic()
                    )
                if actions:
                    self._run_actions(actions)
        except Exception:
            swallow = False
        if swallow:
            return 1
        return _libs[0].CallNextHookEx(None, n_code, w_param, l_param)

    def _mouse_hook_proc(self, n_code, w_param, l_param):
        try:
            if n_code == HC_ACTION:
                if w_param == WM_MOUSEMOVE:
                    kind = "move"
                elif w_param in _BUTTON_DOWN_MSGS:
                    kind = "button"
                elif w_param == WM_MOUSEWHEEL or w_param == WM_MOUSEHWHEEL:
                    kind = "wheel"
                else:
                    kind = ""
                if kind:
                    info = MSLLHOOKSTRUCT.from_address(l_param)
                    with self._lock:
                        actions = self._core.mouse_event(
                            kind, info.pt.x, info.pt.y, info.dwExtraInfo == OUR_TAG, time.monotonic()
                        )
                    if actions:
                        self._run_actions(actions)
        except Exception:
            pass
        return _libs[0].CallNextHookEx(None, n_code, w_param, l_param)

    # ---- turning actions into callbacks

    def _run_actions(self, actions: tuple[str, ...]) -> None:
        """Never blocks: callbacks and the mask key are queued for other threads.

        The hook thread must not call SendInput itself: Windows removes a low-level hook that takes
        too long, and Esc-twice depends on this one.
        """
        for action in actions:
            if action == "probe":
                self._probe_seen.set()
            elif action == "probe_key":
                self._probe_key_seen.set()
            elif action == "mask":
                masker = self._masker
                if masker is not None:
                    masker.submit(self._send_mask)
                else:  # not started (tests, or stopped): nothing to protect
                    self._send_mask()
            elif action == "escape_twice":
                self._submit(self._on_escape_twice, urgent=True)
            elif action == "talk_down":
                self._submit(self._on_talk_down)
            elif action == "talk_up":
                self._submit(self._on_talk_up)
            elif action == "panel":
                if self._on_panel is not None:
                    self._submit(self._on_panel)
            elif action.startswith("user:"):
                kind = action[5:]
                self._submit(lambda kind=kind: self._on_user_input(kind))

    def _submit(self, fn: Callable[[], None], *, urgent: bool = False) -> None:
        dispatcher = self._urgent if urgent else self._events
        if dispatcher is not None:
            dispatcher.submit(fn)
        else:  # not started (or already stopped): run inline, still shielded
            try:
                fn()
            except Exception:
                log.exception("an input-monitor callback failed")

    def _send_mask(self) -> None:
        """Press the mask key so releasing Win or Alt does not open the Start menu or a menu bar."""
        try:
            _inject([key_input(vk=VK_MASK), key_input(vk=VK_MASK, flags=KEYEVENTF_KEYUP)])
        except Exception:
            pass
