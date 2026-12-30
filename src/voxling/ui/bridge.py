"""The one seam between the UI and everything else.

The controller (brain thread, hooks thread, voice) and the widgets never call
each other directly: they talk through the signals on ``Bridge``. Qt delivers
signals emitted from other threads on the UI thread, so emitting is safe from
anywhere.

Payload shapes
--------------
task (``taskChanged``)::

    {"id": "t-3", "title": "Search for Jev", "mode": "background",
     "state": "running" | "waiting" | "done" | "failed" | "stopped",
     "steps": [{"text": 'Click "Search"', "state": "pending" | "running" | "ok" | "failed" | "skipped",
                "detail": ""}],
     "summary": "", "started": 1765800000.0,
     "receipt": {...}}            # at the end, when the job changed or tried something (voxling.brain.receipt)

confirm (``confirmRequested``)::

    {"id": "c-7", "kind": "risk" | "drive" | "workflow" | "limit", "title": 'Click "Send"',
     "detail": "This sends a message.", "timeout_s": 30,
     "x": 812, "y": 440}          # screen px of the target, or None

live (``liveState``): the state of the live conversation, one of ``LIVE_STATES``:

    off           no conversation
    connecting    starting up (under two seconds)
    listening     open and quiet: waiting for the user to speak
    hearing       the user is speaking right now
    thinking      the user stopped; Voxling is working out what to do
    speaking      Voxling is talking
    acting        Voxling is doing something on the computer
    reconnecting  the connection dropped and is being restored
    error         it could not start or could not recover (the label says why)

``voiceLevel(mic, speaker)`` arrives about 20 times a second while a
conversation is on, each 0..1. ``caption(who, text, final)`` carries what was
said: ``who`` is "you" or "voxling", ``text`` is the whole line so far (not a
delta), and ``final`` marks the end of that line. Voxling's line comes in
whole sentences there; ``voiceCaption`` carries the same words for the orb, one
by one as the voice says them.

usage (``liveUsage``)::

    {"seconds": 84, "cost_usd": 0.07, "silence_left_s": 41}   # silence_left_s: None while not counting down

share (``shareChanged``): what Voxling may see (``voxling.core.access.Access.state``)::

    {"shared": False}                                       # the whole screen
    {"shared": True, "hwnd": 1234, "app": "excel", "name": "Excel", "title": "Book1 - Excel",
     "gone": False}                                         # gone: closed or minimised, nothing is sent
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QObject, Signal

from ..core.config import Settings
from ..core.types import SecretStore

# Companion states, in the order a task usually moves through them.
COMPANION_STATES: tuple[str, ...] = ("idle", "listening", "thinking", "working", "paused", "error", "done")
LIVE_STATES: tuple[str, ...] = (
    "off", "connecting", "listening", "hearing", "thinking", "speaking", "acting", "reconnecting", "error",
)


class Bridge(QObject):
    # ----- controller -> UI -------------------------------------------------
    companionState = Signal(str, str)  # state (COMPANION_STATES), short label ("" = none)
    pointerTarget = Signal(int, int, str)  # fly the companion to screen px (x, y) with a label
    pointerRelease = Signal()  # go back to following the user's pointer
    inkDraw = Signal(str, list, int)  # shape (circle|arrow|highlight), params in screen px, ttl_ms (0 = until cleared)
    inkClear = Signal()
    bubble = Signal(str, int)  # text for the speech bubble, ttl_ms
    micLevel = Signal(float)  # 0..1 loudness while listening
    transcript = Signal(str, bool)  # what was heard, final?
    taskChanged = Signal(dict)  # see module docstring
    receiptReady = Signal(dict)  # a Live request's receipt (voxling.brain.receipt); a typed job's is in its task
    confirmRequested = Signal(dict)  # see module docstring
    confirmResolved = Signal(str)  # confirm id: hide its pill (answered or timed out)
    notice = Signal(str, str, str)  # level (info|warn|error), message, hint (what to do)
    modeChanged = Signal(str)  # the active mode changed
    settingsChanged = Signal()  # settings were saved; re-read what you show
    historyChanged = Signal()
    keyCheckResult = Signal(str, bool, str)  # vendor, ok, message
    modelsResult = Signal(str, list)  # vendor, model ids
    busyChanged = Signal(bool)  # a task is running
    liveState = Signal(str, str)  # LIVE_STATES, short label ("" = none)
    voiceLevel = Signal(float, float)  # mic 0..1, speaker 0..1, ~20 Hz while live
    caption = Signal(str, str, bool)  # who ("you" | "voxling"), the whole line so far, final?
    # Voxling's line for the orb, in step with the voice: line number, its words so far, how many characters of them have
    # been spoken (only those are shown), final? Line -1 begins a conversation whose captions come this way (final: ends
    # it, and whole sentences show again).
    voiceCaption = Signal(int, str, int, bool)
    liveUsage = Signal(dict)  # see module docstring
    liveMuted = Signal(bool)  # the microphone is muted (True) or listening (False) in the conversation
    liveCamera = Signal(bool)  # the conversation sees the webcam (True) or the screen (False): the badge by the orb
    privateChanged = Signal(bool, bool)  # a private conversation is on, and it stays on this PC (core.private)
    allowAllChanged = Signal(str)  # Allow everything is "off", on for this "session" or "always" (core.allow_all)
    allowAllOffered = Signal()  # the user said "allow everything": show its warning (only that turns it on)
    standingChanged = Signal()  # what Voxling does without asking changed (core.standing): Settings > Safety shows it
    shareChanged = Signal(dict)  # see module docstring: one window shared, or the whole screen
    mouseHeld = Signal(dict)  # {"held": bool}: Voxling holds the real mouse now (win.handback; the marker by the pointer)

    # ----- UI -> controller -------------------------------------------------
    submitRequested = Signal(str)  # the user typed a request
    stopRequested = Signal()  # Stop button
    confirmAnswered = Signal(str, bool)  # confirm id, approved
    confirmAlways = Signal(str)  # confirm id: "Always allow" was pressed on its pill; its yes follows (core.standing)
    modeSelected = Signal(str)  # the user picked a mode
    liveToggleRequested = Signal()  # start a live conversation, or end the one that is on
    muteToggleRequested = Signal()  # mute or unmute the microphone in the conversation
    cameraOffRequested = Signal()  # the camera badge by the orb: stop looking through the camera
    privateRequested = Signal(str)  # "on", "local" (on this PC only), "off" or "toggle" (core.private)
    showOpenModelsRequested = Signal()  # open the open models guide (to set up an AI on this PC)
    shareRequested = Signal(str)  # "window" (share only the window in front) or "screen" (the whole screen)
    talkPressed = Signal()  # hold-to-talk began (hotkey or mic button)
    talkReleased = Signal()  # hold-to-talk ended
    keyCheckRequested = Signal(str, str, str)  # vendor, model, key ("" = use the saved key)
    modelsRequested = Signal(str, str)  # vendor, key ("" = use the saved key)
    settingsSaved = Signal()  # the UI changed ctx.settings and wants it saved and applied
    demoRequested = Signal()  # run the scripted dry-run demo (onboarding)
    undoRequested = Signal(str)  # the receipt's Undo button (its title for the run): put back the last job
    showPanelRequested = Signal()
    showSettingsRequested = Signal(str)  # page name ("" = last)
    showHistoryRequested = Signal()
    showHistoryAtRequested = Signal(float)  # open History at the run that started about then (epoch seconds)
    showOnboardingRequested = Signal()
    showExamplesRequested = Signal()  # open "What can I say?"
    askTextRequested = Signal(str)  # open the panel with this request in the ask box (not sent)
    speakTestRequested = Signal(str)  # say this out loud once, to check the speakers (setup)
    quitRequested = Signal()
    workflowRunRequested = Signal(str, bool)  # run a saved workflow: its id, rehearse it in Practice?
    workflowsChanged = Signal()  # a workflow was saved, changed or removed (brain/workflows.py)


@dataclass
class AppContext:
    """What every window gets. ``settings`` is the live object: edit it, then
    emit ``bridge.settingsSaved`` to persist and apply."""

    settings: Settings
    secrets: SecretStore
    bridge: Bridge
    version: str = "0.1.0"
    # Registers a top-level window handle as Voxling's own, so it is never
    # treated as the user's target and is hidden from screen capture.
    register_window: Callable[[int], None] = lambda hwnd: None
    # Forgets one when it is destroyed: Windows reuses handles, and a reused one belongs to someone else.
    unregister_window: Callable[[int], None] = lambda hwnd: None
