"""Ties everything together: UI signals, voice, the input hooks and the brain.

Threads: this object lives on the UI thread and owns a second thread running
one asyncio loop (the "brain loop"). UI slots and hook callbacks only hand
work to that loop; nothing here blocks the UI.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Slot

from .brain import history as run_history
from .brain.evidence import UNCONFIRMED_LABEL
from .brain.loop import Brain, BrainDeps, Outcome
from .brain.stall import LoopWatchdog, log_stacks, within
from .core import allow_all, private, service
from .core import spending
from .core.config import Settings, save_settings
from .core.subscription import KEY_NAME as VOXLING, voxling_key
from .core.text import N_, fmt, join, marked
from .core.types import ProviderError, SecretStore
from .win.handback import keeper_of
from .ui.bridge import Bridge
from .workflow_control import WorkflowControl

log = logging.getLogger("voxling.controller")

OFFLINE_VENDORS = ("demo", "fake")
# A press of the conversation shortcut waits this long for a conversation that is still starting or
# ending; after it, that conversation is left behind (its reference dropped, its events muted).
LIVE_LOCK_WAIT_S = 5.0
LIVE_STOP_S = 6.0  # LiveSession.stop's own time limits add up to about this
# The most a conversation may take to start (reading the screen, connecting, opening the audio); each step has
# its own limit inside it, this one catches whatever does not. Past it the start is dropped and the orb says so.
LIVE_START_S = 30.0
LIVE_ERROR_SHOWN_S = 4.0  # how long the orb shows that a conversation could not start, before it rests
# Beside the orb when a conversation could not connect (a press on the orb tries again).
CONNECT_LABEL = N_("Couldn't connect — tap to try again")  # tr: short label beside the round button when a conversation could not connect; tapping or clicking the button tries again


class _StartTimedOut(Exception):
    """A conversation did not finish starting within ``LIVE_START_S``."""
# A private conversation held by typing or holding the shortcut ends this long after its last request
# (the same window in which earlier requests are kept as context).
PRIVATE_IDLE_S = 600.0
# A question a typed request ended with ("Which file?") takes the next request as its answer for this long.
QUESTION_OPEN_S = 300.0
# Right after a question pill closes, the click or key that answered it (and a second click that lands
# where the pill was) is not taken as the user taking over, nor as a press to start or end a conversation.
CONFIRM_GRACE_S = 1.5


def _log_failure(fut) -> None:
    """A job handed to the brain loop failed: say so in the log instead of losing the error."""
    if fut.cancelled():
        return
    exc = fut.exception()
    if exc is not None:
        log.error("a job on the brain loop failed", exc_info=exc)


def _loop_exception(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """An error nobody caught on the brain loop (a task nobody awaited, a callback): log it with its traceback;
    the loop goes on."""
    exc = context.get("exception")
    what = str(context.get("message") or "an error on the brain loop")[:200]
    if isinstance(exc, BaseException):
        log.error("unhandled on the brain loop: %s", what, exc_info=exc)
    else:
        log.error("unhandled on the brain loop: %s", what)


PRIVATE_REQUEST = "(a request with private details, not repeated)"


def memory_line(text: str, limit: int = 200, *, first_line: bool = True) -> str:
    """A request or its outcome as kept for the next typed request: saved keys, key-shaped strings and
    card numbers scrubbed, and a line about a password, a code or a key not repeated at all."""
    from .brain.memory import _sensitive
    from .brain.providers.base import scrub

    text = (text or "").strip()
    line = (text.splitlines()[0] if first_line else " ".join(text.split())) if text else ""
    if _sensitive.search(line):
        return PRIVATE_REQUEST
    return scrub(line)[:limit]


class _KeyOverlay:
    """A SecretStore that answers one name with a key typed in the UI but not saved yet."""

    def __init__(self, base: SecretStore, name: str | None, value: str):
        self._base, self._name, self._value = base, name, value

    def get(self, name: str) -> str | None:
        if self._name and name == self._name and self._value:
            return self._value
        return self._base.get(name)

    def set(self, name: str, value: str) -> None:  # pragma: no cover - never used
        self._base.set(name, value)

    def delete(self, name: str) -> None:  # pragma: no cover - never used
        self._base.delete(name)


class _Events:
    """BrainEvents implemented with Bridge signals (safe from any thread)."""

    def __init__(self, controller: "Controller"):
        self.c = controller

    def state(self, state: str, label: str = "") -> None:
        self.c.bridge.companionState.emit(state, label)
        # An ending (done, stopped, failed) is shown for a moment, then the orb goes back to rest,
        # or to the conversation's own state: it must not stay orange after the job is over.
        if state in ("done", "error") or (state == "paused" and label in ("Stopped", "You took over", UNCONFIRMED_LABEL)):
            self.c.loop.call_soon_threadsafe(self.c._idle_later, 3.0)

    def target(self, x: int, y: int, label: str) -> None:
        self.c.bridge.pointerTarget.emit(int(x), int(y), label)

    def release(self) -> None:
        self.c.bridge.pointerRelease.emit()

    def ink(self, shape: str, params: list[int], ttl_ms: int) -> None:
        self.c.bridge.inkDraw.emit(shape, [int(p) for p in params], int(ttl_ms))

    def ink_clear(self) -> None:
        self.c.bridge.inkClear.emit()

    def say(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        ttl = int(min(14_000, 2_500 + 55 * len(text)))
        self.c.bridge.bubble.emit(text, ttl)
        if not self.c.live_running():  # in a live conversation the model speaks for itself
            self.c.speak(text)

    def task(self, view: dict) -> None:
        self.c.bridge.taskChanged.emit(view)

    def receipt(self, receipt: dict) -> None:
        """A Live request's receipt (a typed job's comes inside its task view)."""
        self.c.bridge.receiptReady.emit(dict(receipt))

    def notice(self, level: str, message: str, hint: str = "") -> None:
        self.c.bridge.notice.emit(level, message, hint)

    def workflows_changed(self) -> None:
        """A conversation saved a workflow: Settings > Workflows shows it."""
        self.c.bridge.workflowsChanged.emit()

    def standing_changed(self) -> None:
        """The user allowed a kind of step for good, on a question's pill or in their own words (``core.standing``):
        it is kept, and Settings > Safety shows it."""
        self.c._save_settings_quietly()
        self.c.bridge.standingChanged.emit()

    def show_settings(self, page: str = "") -> None:
        """Open Voxling's own Settings at a page (the ``voxling.settings`` and ``connections.setup`` skills)."""
        self.c.bridge.showSettingsRequested.emit(str(page or ""))

    async def confirm(self, request: dict) -> bool:
        return await self.c._confirm(request)

    # ---- the live conversation (voxling.brain.live.base.LiveEvents)

    def live_state(self, state: str, label: str = "") -> None:
        self.c.bridge.liveState.emit(state, label or "")
        # Every state: the controller keeps the orb's "Paused" in step with the real pause, and notices an end.
        self.c.loop.call_soon_threadsafe(self.c._watch_live, state)

    def voice_level(self, mic: float, speaker: float) -> None:
        self.c.bridge.voiceLevel.emit(float(mic), float(speaker))

    def caption(self, who: str, text: str, final: bool) -> None:
        self.c.bridge.caption.emit(who, text, bool(final))

    def voice_caption(self, line: int, text: str, spoken: int, final: bool) -> None:
        """The orb's caption, word by word as the voice says it (the panel gets whole sentences: ``caption``)."""
        self.c.bridge.voiceCaption.emit(int(line), text, int(spoken), bool(final))

    def live_usage(self, info: dict) -> None:
        self.c.bridge.liveUsage.emit(dict(info))

    def live_camera(self, on: bool) -> None:
        """The camera is on (frames come from it) or off: the badge by the orb follows."""
        self.c.bridge.liveCamera.emit(bool(on))

    def private(self, what: str) -> None:
        """The user said "private mode" (on, local or off) in the conversation."""
        self.c.loop.call_soon_threadsafe(self.c._set_private, what)

    def allow_all(self, what: str) -> None:
        """The user said "allow everything" ("offer": the warning opens; it never turns on by voice) or
        "ask me first again" ("off") in the conversation."""
        self.c.loop.call_soon_threadsafe(self.c._allow_all_said, what)

    def set_mode(self, mode: str) -> None:
        """The user asked, in the conversation, to change how Voxling acts."""
        self.c.on_mode_selected(mode)
        name = {"dry-run": N_("Practice"), "guide": N_("Show me how"), "background": N_("In the background"),
                "drive": N_("Use my mouse")}.get(mode)
        if name and self.c.settings.mode == mode:
            self.c.bridge.notice.emit("info", fmt("Voxling now works this way: {mode}.", mode=marked(name)), "")


class _SessionEvents:
    """The events of one conversation. Once the controller has left a stuck conversation behind,
    whatever it still reports is dropped (a question it asks is a no), so it cannot change the orb,
    show a notice or end a newer conversation."""

    def __init__(self, inner: _Events) -> None:
        self._inner = inner
        self.active = True

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if self.active or not callable(attr):
            return attr
        if asyncio.iscoroutinefunction(attr):
            async def refused(*_args: Any, **_kw: Any) -> bool:
                return False

            return refused
        return lambda *_args, **_kw: None


class Controller(QObject):
    def __init__(self, settings: Settings, secrets: SecretStore, bridge: Bridge):
        super().__init__()
        # What talks, plans and speaks sees the settings and keys through Voxling's service while a Voxling key is
        # saved (core.service); without one these are the user's own, unchanged.
        service.configure(settings)
        self.settings: Any = service.engine_settings(settings, secrets)
        self.secrets: Any = service.engine_secrets(secrets)
        self.bridge = bridge
        self.problems: list[str] = []  # what could not be started, in plain words

        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="voxling-brain", daemon=True)

        self.capture: Any = None
        self.shell: Any = None
        self.elements: Any = None
        self.input: Any = None
        self.monitor: Any = None
        self.recorder: Any = None
        self.tts: Any = None
        self._stt: Any = None
        self._stt_key: tuple | None = None
        self.brain: Brain | None = None
        self.events = _Events(self)

        self._task: asyncio.Task | None = None
        self._task_lock: asyncio.Lock | None = None  # one task start at a time (made on the brain loop)
        self._confirms: dict[str, asyncio.Future] = {}
        self._confirm_requests: dict[str, dict] = {}  # each open question as it was asked ("Always allow": core.standing)
        self._confirm_seq = 0
        self._pill_closed_t = 0.0  # time.monotonic() when a question pill was last answered or closed
        self._live_toggle_t = 0.0
        # The "may Voxling use the mouse?" answer the last save had: a change forgets session approvals.
        self._drive_fallback_seen = settings.drive_fallback
        self._private_setting_seen = (bool(settings.private_always), bool(settings.private_local))
        self._allow_all_seen = settings.allow_all  # Allow everything as the last save had it (core.allow_all)
        self._pending_question: tuple[str, str] | None = None  # (original request, question)
        self._question_t = 0.0  # time.monotonic() when it was asked
        self._question_owner: tuple[str, str] | None = None  # the provider that asked it
        self._memory: list[tuple[str, str]] = []  # recent (request, outcome)
        self._memory_t = 0.0
        self._memory_owner: tuple[str, str] | None = None  # the provider that produced the memory
        self._memory_gen = run_history.history_generation  # Clear history changes it: the memory goes too
        # Esc twice bumps this; work that was in flight when it changed (a transcription, a
        # conversation still connecting) must not start anything afterwards.
        self._stop_gen = 0
        self._live_start: asyncio.Future | None = None  # a conversation that is still connecting
        self._transcribing: asyncio.Future | None = None  # a hold-to-talk transcription in flight
        self._instant_state: Any = None
        self._listening = False
        self._voice_lock: asyncio.Lock | None = None
        self.live: Any = None  # the live conversation (voxling.brain.live.session.LiveSession) or None
        self._live_events: _SessionEvents | None = None  # the events self.live reports through
        self._ending: _SessionEvents | None = None  # the events of a conversation _stop_live is ending
        self._live_gen = 0  # bumped when a stuck conversation is left behind
        self._live_lock: asyncio.Lock | None = None
        self._touch_paused = False  # the orb shows "Paused" because the user's touch paused Voxling (win.handback)
        self._watchdog: LoopWatchdog | None = None
        self._own_windows: list[int] = []
        self._activity = 0
        self._last_esc_notice = 0.0
        self.workflows = WorkflowControl(self)  # saved workflows: "save that as …", "start my morning routine"
        self._private_seq = 0  # bumped by every request in a private conversation (its idle timer)
        self._private_used = False  # a request was made in the private conversation that is on
        self._private_quiet = False  # starting private mode says nothing (Voxling starting with "always private")
        self._private_keep = False  # the conversation is ending because private mode now stays on this PC
        self._unsubscribe_private = private.subscribe(self._on_private_changed)
        self._unregister_private = private.on_end(self._forget_private)
        # Where Voxling may look and act: one shared window, and Settings > Apps (voxling.core.access).
        from .core import access as _access

        self.access = _access.Access(settings)
        _access.install(self.access)
        self.access.subscribe(self._on_share_changed)
        self.access.on_used(self._on_app_used)

        b = bridge
        b.submitRequested.connect(self.on_submit)
        b.stopRequested.connect(self.on_stop)
        b.confirmAnswered.connect(self.on_confirm_answered)
        b.confirmAlways.connect(self.on_confirm_always)
        b.modeSelected.connect(self.on_mode_selected)
        b.talkPressed.connect(self.on_talk_pressed)
        b.talkReleased.connect(self.on_talk_released)
        b.keyCheckRequested.connect(self.on_key_check)
        b.modelsRequested.connect(self.on_models_requested)
        b.settingsSaved.connect(self.on_settings_saved)
        b.demoRequested.connect(self.on_demo)
        b.undoRequested.connect(self.on_undo)
        b.speakTestRequested.connect(self.on_speak_test)
        b.liveToggleRequested.connect(self.on_live_toggle)
        b.muteToggleRequested.connect(self.on_mute_toggle)
        b.cameraOffRequested.connect(self.on_camera_off)
        b.workflowRunRequested.connect(self.workflows.on_run_requested)
        b.privateRequested.connect(self.on_private_requested)
        b.shareRequested.connect(self.on_share_requested)

    # ------------------------------------------------------------------ lifecycle

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.set_exception_handler(_loop_exception)
        self._voice_lock = asyncio.Lock()
        self._live_lock = asyncio.Lock()
        self.loop.run_forever()

    def start(self) -> None:
        """Build the backends and start listening. Never raises: problems are
        collected in ``self.problems`` and shown as notices."""
        if self.settings.mode == "drive" and not self.settings.drive_allowed:
            # "--mode drive" or an edited settings file: the real mouse needs the user's consent first.
            self.settings.mode = "background"
            self.bridge.modeChanged.emit(self.settings.mode)
        self._thread.start()
        # Logs where the brain loop is stuck if it ever stops answering (code locations only).
        self._watchdog = LoopWatchdog(self.loop, name="brain")
        self._watchdog.start()
        self._build_backends()
        gate = self._make_gate()
        self.brain = Brain(
            BrainDeps(
                settings=self.settings,
                capture=self.capture,
                elements=self.elements,
                shell=self.shell,
                input_backend=self.input,
                monitor=self.monitor,
                gate=gate,
                events=self.events,
                make_provider=self._make_provider,
                fast_spec=self._fast_spec,
                decider=self._decider,
                secrets=self.secrets,
            )
        )
        self._go(self._load_skills())
        self._apply_private_setting(quiet=True)
        for hwnd in self._own_windows:
            self._register_now(hwnd)
        for p in self.problems:
            self.bridge.notice.emit("warn", p, "")

    def _try(self, what: str, fn):
        try:
            return fn()
        except Exception as exc:
            log.exception("could not start %s", what)
            self.problems.append(fmt("{part} is not available ({error}).",  # tr: {part} is a part of Voxling, such as "Screen capture"; {error} is a technical reason
                                     part=marked(what), error=f"{type(exc).__name__}: {str(exc)[:120]}"))
            return None

    def _build_backends(self) -> None:
        def dpi():
            from .win.dpi import ensure_dpi_aware

            ensure_dpi_aware()

        self._try(N_("High-DPI support"), dpi)

        def capture():
            from .win.capture import ScreenCapture

            return ScreenCapture()

        def shell():
            from .win.shell import WindowsShell

            return WindowsShell()

        def elements():
            from .win.uia import UIAElements

            return UIAElements()

        def input_backend():
            from .win.input import SendInputBackend

            return SendInputBackend()

        def monitor():
            from .win.hooks import InputMonitor

            m = InputMonitor(
                on_escape_twice=self._hook_escape,
                on_user_input=self._hook_user_input,
                on_talk_down=self._hook_talk_down,
                on_talk_up=self._hook_talk_up,
                on_panel=self._hook_panel,
                talk_hotkey=self.settings.hotkey_talk,
                panel_hotkey=self.settings.hotkey_panel,
                pointer_tolerance_px=self.settings.pointer_tolerance_px,
            )
            m.start()
            return m

        def recorder():
            from .voice import MicRecorder

            return MicRecorder()

        self.capture = self._try(N_("Screen capture"), capture)
        self.shell = self._try(N_("Window control"), shell)
        if self.shell is not None:
            try:
                from .skills import apps as _apps_skills

                _apps_skills.use_shell(self.shell)  # the skills share the app index and Voxling's own windows
            except Exception:
                log.debug("the apps skills could not share the window shell", exc_info=True)
        self.elements = self._try(N_("Accessibility (UI Automation)"), elements)
        self._limit_backends()
        self.input = self._try(N_("Mouse and keyboard control"), input_backend)
        self.monitor = self._try(N_("The stop shortcut and hold-to-talk"), monitor)
        if self.input is not None:
            self.input = self._keep_pointer(self.input, getattr(self.shell, "unscoped", self.shell))
        self.recorder = self._try(N_("The microphone"), recorder)
        self.tts = self._try(N_("Spoken replies"), self._make_tts)

    def _keep_pointer(self, backend: Any, raw_shell: Any) -> Any:
        """Wrap the real input so the pointer (and the window in front) go back to the user after each burst,
        and the user's own touch pauses Voxling (``win.handback``)."""
        try:
            from .win.handback import PointerKeeper

            activate = getattr(raw_shell, "activate", None)  # the user's own window, even outside what is shared
            return PointerKeeper(backend, settings=self.settings, monitor=self.monitor, activate=activate,
                                 on_marker=lambda on: self.bridge.mouseHeld.emit({"held": bool(on)}))
        except Exception:
            log.exception("the pointer keeper could not start; the mouse is not handed back")
            return backend

    def _limit_backends(self) -> None:
        """Wrap capture, UI Automation and the window in front so every path that sees the screen sees
        only what the user shares (``voxling.win.scoped``)."""
        raw = self.shell
        if raw is not None:
            from .skills.app_rules import opened_by

            self.access.attach(layers=getattr(raw, "layers", None), window=getattr(raw, "layer", None),
                               opens=(lambda target: opened_by(raw, target)) if hasattr(raw, "resolve") else None)
        try:
            from .win.scoped import wrap

            self.capture, self.shell, self.elements = wrap(self.access, self.capture, raw, self.elements)
        except Exception:
            log.exception("the screen could not be limited to a shared window")

    # ------------------------------------------------------------------ sharing one window

    @Slot(str)
    def on_share_requested(self, op: str) -> None:
        """From the tray menu or the panel: "window" shares only the window in front, "screen" all of it."""
        self._go(self._share_and_say(op if op in ("window", "screen") else "screen", ""))

    async def _share_and_say(self, op: str, who: str) -> None:
        ok, message = await self.share(op, who)
        self.bridge.notice.emit("info" if ok else "warn", message, "")

    async def share(self, op: str, who: str = "") -> tuple[bool, str]:
        """Share only one window (``who``: an app or a word of its title, "" = the window in front) or
        the whole screen again. (done, a sentence for the user)."""
        from .core.access import app_key, pick_window

        a = self.access
        if op == "screen":
            if a.unshare():
                return True, N_("Voxling can see the whole screen again.")
            return True, N_("Voxling already sees the whole screen.")
        raw = getattr(self.shell, "unscoped", self.shell)
        if raw is None:
            return False, N_("Voxling could not start its screen and window access.")
        window = None
        try:
            if who.strip():
                layers = await asyncio.to_thread(getattr(raw, "layers", lambda: []))
                window = pick_window(who, layers, a.known_apps())
                if window is None:
                    return False, fmt('Voxling could not find a window for "{name}". Open it first.', name=who[:40])
            else:
                window = await asyncio.to_thread(raw.foreground)
        except Exception:
            log.warning("finding the window to share failed", exc_info=True)
            return False, N_("Voxling could not find that window.")
        if window is not None and not getattr(window, "app", "") and getattr(raw, "window_info", None):
            window = await asyncio.to_thread(raw.window_info, window.hwnd) or window
        problem = a.share(window)
        if problem:
            return False, problem
        shared = a.shared
        name = shared.name if shared else app_key(getattr(window, "app", ""))
        return True, fmt("Voxling now sees only {app}, and acts only there. Say \"share the whole screen\" to widen it.",
                         app=name)

    def _on_share_changed(self, state: dict) -> None:
        """Any thread: show what is shared, and tell a running conversation."""
        self.bridge.shareChanged.emit(dict(state))
        name = str(state.get("name") or "")
        if state.get("shared") and state.get("gone"):
            self.bridge.notice.emit("info", fmt("{app} is closed or minimised, so Voxling is not sending any picture "
                                                "of the screen.", app=name),
                                    N_('Open it again, or say "share the whole screen".'))
            note = (f"[Voxling] The shared window ({name}) is closed or minimised: no picture of the screen is sent "
                    "and you cannot act until it is back or the user shares the whole screen. Tell the user if it "
                    "matters.")
        elif state.get("shared"):
            note = (f"[Voxling] The user now shares only {name}: you see only that window (the rest of the screen is "
                    "grey) and you can act only in it. For anything elsewhere, ask them to say \"share the whole "
                    "screen\".")
        else:
            note = "[Voxling] The user shares the whole screen again."
        live = self.live
        if live is not None:
            try:
                self.loop.call_soon_threadsafe(live.note, note)
            except RuntimeError:
                pass

    def _on_app_used(self, _app: str, _name: str) -> None:
        """Voxling acted in an app for the first time: Settings > Apps lists it from now on."""
        try:
            self.loop.call_soon_threadsafe(self._save_settings_quietly)
        except RuntimeError:
            self._save_settings_quietly()

    async def _load_skills(self) -> None:
        """Import the background skill modules once, off the brain loop, so the first request or
        conversation does not wait for them. A module that fails to load is logged and left out."""
        try:
            from .skills.base import load_all

            skills = await asyncio.to_thread(load_all)
            log.info("background skills: %d loaded", len(skills))
        except Exception as exc:
            log.warning("background skills could not be loaded: %s", type(exc).__name__)

    def _make_gate(self):
        from .core.safety import SafetyGate

        return SafetyGate(confirmations=self.settings.confirmations, access=self.access,
                          allow_all=allow_all.active(self.settings))

    def _make_tts(self):
        from .voice import make_tts

        return make_tts(self.settings, self.secrets)

    def _here(self, spec: str) -> bool:
        """``spec`` runs on this PC (or is the offline practice model)."""
        from .brain.memory import _local_spec

        vendor = (spec or "").split(":", 1)[0].strip().lower()
        return vendor in OFFLINE_VENDORS or _local_spec(self.settings, spec)

    def _make_provider(self, spec: str):
        from .brain.providers import make_provider

        if private.local_only() and not self._here(spec):
            raise private.CloudBlocked()  # private and on this PC only: never an online model
        return make_provider(spec, self.settings, self.secrets)

    def _fast_spec(self, spec: str) -> str:
        from .brain.providers import fast_spec_for

        fast = fast_spec_for(spec, self.settings)
        if private.local_only() and not self._here(fast):
            return spec  # the quick model is online: the model on this PC does it
        return fast

    def _decider(self):
        """The decision model for quick checks, or None for the fast chat model. Never raises: a
        decision model that cannot be set up (no key, no account ID) leaves the chat model to answer."""
        from .brain.decide import decision_backend

        if private.local_only() and (self.settings.decider or "auto") != "ollama":
            return None  # the chat model on this PC decides; Ollama's decision model is this PC's too
        try:
            return decision_backend(self.settings, self.secrets)
        except Exception as exc:
            log.warning("the decision model is not usable (%s); the chat model answers instead", type(exc).__name__)
            return None

    def shutdown(self) -> None:
        # Let go of held keys and buttons first, here: the brain loop may never get to it.
        if self.input is not None:
            self._release_input()
        self._unsubscribe_private()
        self._unregister_private()
        if self.live is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._stop_live(), self.loop).result(timeout=3.0)
            except Exception:
                log.debug("ending the conversation at shutdown failed", exc_info=True)
        try:
            if self.brain is not None:
                self.loop.call_soon_threadsafe(self._emergency_stop, False)
        except RuntimeError:
            pass
        for obj, name in ((self.input, "flush_clipboard"),  # a paste puts your clipboard back first
                          (self.monitor, "stop"), (self.tts, "stop"), (self.tts, "close"),
                          (self.recorder, "cancel"), (self.elements, "close"), (self.capture, "close")):
            fn = getattr(obj, name, None)
            if fn is not None:
                try:
                    fn()
                except Exception:
                    log.exception("shutdown: %s.%s failed", type(obj).__name__, name)
        try:
            asyncio.run_coroutine_threadsafe(self._close_clients(), self.loop).result(timeout=2.0)
        except Exception:
            pass
        if self._watchdog is not None:
            self._watchdog.stop()
        try:
            self.loop.call_soon_threadsafe(self.loop.stop)
        except RuntimeError:
            pass
        self._thread.join(timeout=2.0)

    async def _close_clients(self) -> None:
        """Close pooled HTTP connections (model providers, speech-to-text)."""
        try:
            from .brain.providers import close_shared_clients

            await close_shared_clients()
        except Exception:
            log.debug("closing provider clients failed", exc_info=True)
        try:
            from .voice import stt

            await stt.aclose()
        except Exception:
            log.debug("closing speech clients failed", exc_info=True)

    # ------------------------------------------------------------------ Voxling's own windows

    def register_window(self, hwnd: int) -> None:
        """A window of ours: never a target, never in screenshots."""
        hwnd = int(hwnd)
        if hwnd and hwnd not in self._own_windows:
            self._own_windows.append(hwnd)
        if self.shell is not None:
            self._register_now(hwnd)

    def unregister_window(self, hwnd: int) -> None:
        """A window of ours was destroyed. Windows reuses handles, so a reused one must not stay 'ours'."""
        hwnd = int(hwnd)
        if hwnd in self._own_windows:
            self._own_windows.remove(hwnd)
        forget = getattr(self.shell, "unregister_own_window", None) if self.shell is not None else None
        if forget is not None:
            try:
                forget(hwnd)
            except Exception:  # noqa: BLE001
                log.debug("forgetting an own window failed", exc_info=True)

    def _register_now(self, hwnd: int) -> None:
        try:
            self.shell.register_own_window(hwnd)
            exclude = getattr(self.shell, "exclude_from_capture", None)
            # Only when screenshots may not show Voxling: Voxling's own pictures leave it out either way.
            if exclude is not None and not getattr(self.settings, "screenshots_show_voxling", True):
                exclude(hwnd)
        except Exception:
            log.exception("register_window failed")

    # ------------------------------------------------------------------ helpers

    def _go(self, coro) -> None:
        """Run a coroutine on the brain loop from any thread."""
        asyncio.run_coroutine_threadsafe(coro, self.loop).add_done_callback(_log_failure)

    def speak(self, text: str) -> None:
        if self.tts is not None and self.settings.tts_enabled:
            try:
                self.tts.speak(text)
            except Exception:
                log.exception("speak failed")

    @Slot(str)
    def on_speak_test(self, text: str) -> None:
        """Setup's speaker check: one sentence out loud, even with spoken replies off (the user asked)."""
        if self.tts is None or not text.strip():
            return
        try:
            self.tts.stop()
            self.tts.speak(text)
        except Exception:
            log.exception("the speaker check could not speak")

    def _quiet(self) -> None:
        if self.tts is not None:
            try:
                self.tts.stop()
            except Exception:
                log.exception("tts stop failed")

    def _provider_owner(self, provider_spec: str | None) -> tuple[str, str]:
        """Who receives the planner's prompts: the model spec and the address it is reached at."""
        spec = (provider_spec or self.settings.provider or "").strip()
        vendor = spec.split(":", 1)[0].strip().lower()
        return spec, str((self.settings.base_urls or {}).get(vendor, "")).strip()

    def _local_model_selected(self) -> bool:
        """The user picked a model that runs on this PC (Ollama, LM Studio, or a server at this PC's address)."""
        s = self.settings
        try:
            from .brain.providers.catalog import canonical_vendor

            vendor = canonical_vendor(s.vendor())
        except Exception:
            vendor = s.vendor().strip().lower()
        if vendor in ("ollama", "lmstudio"):
            return True
        if vendor == "openai-compatible":
            from urllib.parse import urlsplit

            from .brain.providers.base import is_loopback

            url = str((s.base_urls or {}).get("openai-compatible", "")).strip()
            try:
                return is_loopback(urlsplit(url).hostname)
            except ValueError:
                return False
        return False

    def _conversation_stays_here(self) -> bool:
        """A conversation would run wholly on this PC: a model here, Whisper or a speech server here, and
        Windows voices (brain/live/voice_parts.py)."""
        try:
            from .brain.live.engines import conversation_engine
            from .brain.live.voice_parts import stays_on_pc

            return (conversation_engine(self.settings, self.secrets) == "own"
                    and stays_on_pc(self.settings, self.secrets))
        except Exception:  # noqa: BLE001 - cannot tell: treat it as online
            log.warning("could not tell whether a conversation stays on this PC", exc_info=True)
            return False

    def _live_through_own_model(self) -> bool:
        """The conversation that is on talks through the chosen provider's own model (brain/live/cascade.py)."""
        from .brain.providers.catalog import canonical_vendor

        backend = getattr(getattr(self.live, "d", None), "backend", None)
        spec = str(getattr(backend, "memory_spec", "") or "")
        return bool(spec) and spec.split(":", 1)[0] == canonical_vendor(self.settings.vendor())

    def _live_stays_here(self) -> bool:
        """The conversation that is on runs wholly on this PC."""
        backend = getattr(getattr(self.live, "d", None), "backend", None)
        return getattr(backend, "stays_on_pc", False) is True

    def _paid(self, provider_spec: str | None = None) -> bool:
        """Whether a task with this model costs money (not the demo, not a model on this PC or network)."""
        from .brain.providers.catalog import self_hosted

        return not self_hosted((provider_spec or self.settings.provider or "").strip(), self.settings)

    def _conversation_paid(self) -> bool:
        """Whether a conversation costs money: always with Google's or OpenAI's live models, also when a model on this
        PC does the typed work; through the user's own model, when that, its ears or its voice are paid."""
        if self.settings.vendor() in OFFLINE_VENDORS:
            return False
        try:
            from .brain.live.engines import conversation_engine
            from .brain.live.voice_parts import costs

            return conversation_engine(self.settings, self.secrets) != "own" or costs(self.settings, self.secrets)
        except Exception:  # noqa: BLE001 - cannot tell: the limits count
            log.warning("could not tell whether a conversation costs money", exc_info=True)
            return True

    def _spending_blocked(self) -> bool:
        """The day or month spending limit is used up: say so and return True (nothing paid starts).

        Fails closed: when the limits cannot be checked (the spending record cannot be read), it says so
        and returns True as well."""
        try:
            status = spending.blocked(self.settings)
        except Exception:
            log.warning("checking the spending limits failed", exc_info=True)
            message, hint = spending.unreadable_words()
            self.bridge.notice.emit("warn", message, hint)
            return True
        if status is None:
            return False
        message, hint = spending.blocked_words(status)
        self.bridge.notice.emit("warn", message, hint)
        return True

    def _on_task_spending(self, watch: "spending.Watch") -> None:
        """A typed task reached 80% of a limit (say so) or the limit (stop it). On the brain's loop."""
        while (status := watch.take()) is not None:
            if status.level == "over":
                message, hint = spending.words(status, ending=True)
                self.bridge.notice.emit("info", message, hint)
                if self.brain is not None:
                    self.brain.stop()
                return
            message, hint = spending.words(status, ending=False)
            self.bridge.notice.emit("info", message, hint)

    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def _idle_later(self, delay: float = 4.0) -> None:
        self._activity += 1
        seq = self._activity

        def maybe() -> None:
            if seq == self._activity and not self.busy() and not self._listening:
                self.bridge.companionState.emit("idle", "")

        self.loop.call_later(delay, maybe)

    # ------------------------------------------------------------------ requests

    @Slot(str)
    def on_submit(self, text: str) -> None:
        if text and text.strip():
            self._go(self._handle_request(text.strip(), self._stop_gen))

    @Slot()
    def on_demo(self) -> None:
        self._go(self._start_task("Show me how Voxling works", "dry-run", None, provider_spec="demo:",
                                  gen=self._stop_gen))

    @Slot(str)
    def on_undo(self, title: str) -> None:
        """The receipt's Undo button."""
        self._go(self._start_undo(title or "Undo that", self._stop_gen))

    async def _start_undo(self, title: str, gen: int | None = None) -> None:
        if self.brain is None:
            return
        await self._start_task(title, self.settings.mode, None, gen=gen, undo=True)

    @Slot()
    def on_stop(self) -> None:
        self.loop.call_soon_threadsafe(self._emergency_stop, True)

    async def _handle_request(self, text: str, gen: int | None = None) -> None:
        """``gen``: ``_stop_gen`` when the request was made; after Esc twice it starts nothing."""
        from .brain.memory import local_command

        s = self.settings
        paused = keeper_of(getattr(self, "input", None))
        if paused is not None and paused.paused and not self.live_running() and self._answer_pause(text):
            return  # "continue" after the user's touch paused Voxling: the paused task goes on
        switch = private.match_phrase(text)
        if switch is not None:
            # "Private mode", "وضع خاص", "modo privado"...: handled here, never sent to a model or kept.
            self._set_private(switch)
            return
        said = allow_all.match_phrase(text)
        if said is not None:
            # "Allow everything", "stop asking me": only the warning opens; the user turns it on there.
            self._allow_all_said(said)
            return
        if private.active() and not self.live_running():
            self._private_used = True
            self._private_seq += 1
        local = await asyncio.to_thread(local_command, text, s)
        if gen is not None and gen != self._stop_gen:
            return  # Esc twice since the request was sent
        if local is not None:
            # No cloud planner, online TTS, run log or follow-up buffer for
            # commands that display or change personal information.
            self.bridge.bubble.emit(local, 14000)
            return
        from .brain.undo import is_undo_request

        if is_undo_request(text) and self.brain is not None:
            # "Undo that", typed: the last job's changes go back through the normal checks (brain.undo), with no
            # model involved, also while a conversation is on.
            self._pending_question = None
            await self._start_undo(text, gen)
            return
        if self.brain is None or self.capture is None or self.shell is None:
            self.bridge.notice.emit(
                "error", N_("Voxling could not start its screen and window access."),
                N_("Restart Voxling. The log file has details."),
            )
            return
        try:
            from .core.access import match_share

            share = match_share(text)
        except Exception:
            log.exception("the share matcher failed")
            share = None
        if share is not None:
            # "Only look at Excel" / "share the whole screen": done here, no model needed.
            ok, message = await self.share(*share)
            self.bridge.bubble.emit(message, 8000)
            if not self.live_running():
                self.speak(message)
            return
        waiting, self._pending_question = self._pending_question, None  # answered now, or left behind by a new request
        if self.live_running():
            self.live.send_text(text)  # typed while talking: part of the same conversation
            return
        if await self.workflows.handle_typed(text, gen):
            return  # saved or started a workflow (brain/workflows.py)
        request = text
        if waiting is not None and time.monotonic() - self._question_t <= QUESTION_OPEN_S:
            original, question = waiting
            if self._question_owner == self._provider_owner(None):  # never hand it to another provider
                request = f'{original}\n(You asked: "{question}" The user answered: "{text}")'

        lines = None
        try:
            from .core.instant import InstantState, match_instant

            if self._instant_state is None:
                self._instant_state = InstantState()
            lines = match_instant(text, self._instant_state)
        except Exception:
            log.exception("instant matcher failed")
            lines = None
        if lines is not None:
            request = text  # "open Notepad", "volume up": complete by itself, whatever was asked before

        if lines is None:
            vendor = s.vendor()
            if vendor not in OFFLINE_VENDORS and not s.disclosure_accepted:
                self.bridge.notice.emit(
                    "warn",
                    N_("Before Voxling can look at your screen, it needs you to accept what it sends to the AI service."),
                    N_("Finish setup to continue."),
                )
                self.bridge.showOnboardingRequested.emit()
                return
            if self._paid() and self._spending_blocked():
                return
        await self._start_task(request, s.mode, lines, gen=gen)

    async def _start_task(self, request: str, mode: str, lines: list[str] | None, provider_spec: str | None = None,
                          gen: int | None = None, undo: bool = False, job=None) -> None:
        """Start a request as the task (``job(mode)``: a coroutine to run instead, such as a workflow)."""
        gen = self._stop_gen if gen is None else gen
        if self._task_lock is None:
            self._task_lock = asyncio.Lock()
        # One start at a time: two requests close together must not both run, and Esc twice while
        # this one waits (for the last task to end) must win.
        async with self._task_lock:
            if gen != self._stop_gen:
                return
            if self.busy():
                assert self._task is not None and self.brain is not None
                self.brain.stop()
                self._task.cancel()
                # asyncio.wait: however the last task ends (even cancelled twice), this one goes on.
                await asyncio.wait({self._task}, timeout=3.0)
                if gen != self._stop_gen:
                    return
            if mode == "drive" and not self.settings.drive_allowed:
                mode = "background"  # never the real mouse without the user's consent
            self._quiet()
            self.bridge.inkClear.emit()
            self._activity += 1
            self._task = asyncio.create_task(job(mode) if job is not None else
                                             self._run_task(request, mode, lines, provider_spec, undo=undo))

    async def _run_task(self, request: str, mode: str, lines: list[str] | None, provider_spec: str | None,
                        undo: bool = False) -> None:
        assert self.brain is not None
        self.bridge.busyChanged.emit(True)
        owner = self._provider_owner(provider_spec)
        if time.time() - self._memory_t > 600 or owner != self._memory_owner:
            self._memory.clear()  # earlier requests go only to the provider that handled them
        remembering = self._memory_on(owner[0])
        gen = self._memory_gen
        outcome = Outcome("failed", "")
        watch = None
        if lines is None and self._paid(provider_spec):
            loop = asyncio.get_running_loop()
            box: list = []

            def heard() -> None:  # any thread: act on the brain's loop
                if box:
                    loop.call_soon_threadsafe(self._on_task_spending, box[0])

            watch = spending.Watch(self.settings, conversation=False, notify=heard)
            box.append(watch)
        try:
            if undo:
                outcome = await self.brain.run(request, mode, undo=True)
            else:
                outcome = await self.brain.run(
                    request, mode, lines=lines, earlier=list(self._memory), provider_spec=provider_spec
                )
        finally:
            if watch is not None:
                watch.close()
            self.bridge.busyChanged.emit(False)
            self._clear_pause()  # a pause by the user's touch never outlives the task it paused
        self.workflows.note_finished(request, outcome)
        if outcome.state == "waiting":
            self._pending_question = (request, outcome.question)
            self._question_t = time.monotonic()
            self._question_owner = owner
        elif lines is None and not undo and remembering and gen == run_history.history_generation \
                and self._memory_on(owner[0]):
            self._memory.append((memory_line(request), memory_line(outcome.summary or outcome.state, first_line=False)))
            self._memory = self._memory[-6:]
            self._memory_t = time.time()
            self._memory_owner = owner
        self.bridge.historyChanged.emit()
        if outcome.state != "waiting":
            self._idle_later(2.5 if outcome.state == "done" else 5.0)
        if private.active() and self._private_used:
            self._private_idle_later()

    def _memory_on(self, spec: str) -> bool:
        """Whether earlier typed requests may be kept for the next one, which goes to ``spec``: only as
        Settings > Privacy allows (memory and history on; shared with the model, or a model on this PC),
        and never across Clear history (what was cleared is not kept here either). The task loop asks
        again for each turn's model."""
        from .brain.memory import allowed

        if self._memory_gen != run_history.history_generation:
            self._memory.clear()
            self._memory_gen = run_history.history_generation
        if not allowed(self.settings, spec, history=True):
            self._memory.clear()
            return False
        return True

    def _emergency_stop(self, announce: bool = True) -> None:
        """Stop everything now. Runs on the brain loop."""
        was_busy = self.busy()
        self._stop_gen += 1  # nothing that was in flight may start anything from here on
        from .brain.executor import forget_session_approvals

        forget_session_approvals()  # "stop everything" also takes back "you may use my mouse"
        for pending in (self._live_start, self._transcribing):
            if pending is not None and not pending.done():
                pending.cancel()  # a conversation still connecting, speech still being transcribed
        if self.live_running():
            try:
                self.live.stop_actions()
            except Exception:
                log.exception("stopping live actions failed")
            # "stop everything" includes listening. The conversation is let go of now, not when the
            # task first runs, so a new one started meanwhile is never the one ended.
            asyncio.ensure_future(self._end_live(*self._detach_live()))
        if self.brain is not None:
            self.brain.stop()
        for fut in list(self._confirms.values()):
            if not fut.done():
                fut.set_result(False)
        self._quiet()
        if self._listening:
            self._listening = False
            asyncio.ensure_future(self._discard_recording())
        if self.input is not None:
            self.loop.run_in_executor(None, self._release_input)
            keeper = keeper_of(self.input)
            if keeper is not None:
                self.loop.run_in_executor(None, keeper.reset)  # the pointer goes back; a pause is forgotten
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._pending_question = None
        self._touch_paused = False  # the keeper's pause is forgotten above; the orb shows what follows
        if announce and was_busy:
            self.bridge.companionState.emit("paused", N_("Stopped"))
            self._idle_later(2.5)
        elif not was_busy:
            self.bridge.companionState.emit("idle", "")
            self.bridge.inkClear.emit()

    def _release_input(self) -> None:
        try:
            self.input.release_all()
        except Exception:
            log.exception("release_all failed")

    # ------------------------------------------------------------------ confirmations

    async def _confirm(self, request: dict) -> bool:
        self._confirm_seq += 1
        cid = f"c-{self._confirm_seq}"
        fut: asyncio.Future = self.loop.create_future()
        self._confirms[cid] = fut
        self._confirm_requests[cid] = request
        from .core import guest_card

        # A guest card has a box to type an address in: it waits longer than a yes-or-no question.
        timeout = int(guest_card.seconds(request, max(5, int(self.settings.confirm_timeout_s))))
        self.bridge.confirmRequested.emit({**request, "id": cid, "timeout_s": timeout})
        self.bridge.companionState.emit("paused", N_("Waiting for you"))
        try:
            return bool(await asyncio.wait_for(fut, timeout))
        except asyncio.TimeoutError:
            return False  # an unanswered confirmation is a "no"
        finally:
            self._confirms.pop(cid, None)
            self._confirm_requests.pop(cid, None)
            self._pill_closed_t = time.monotonic()
            self.bridge.confirmResolved.emit(cid)
            # The question is answered: no longer "waiting for you".
            self.bridge.companionState.emit("working" if self.busy() else "idle", "")

    @Slot(str)
    def on_confirm_always(self, cid: str) -> None:
        """"Always allow" was pressed on the question's pill. Noted on the question itself, at once and before its yes
        arrives; whoever asked decides what it means (``core.standing``: only a kind that is not sensitive is ever
        allowed for good, and a question that did not offer it takes nothing)."""
        from .core import standing

        request = self._confirm_requests.get(str(cid))
        if request is not None and standing.offered(request):
            standing.accept(request, "button")

    @Slot(str, bool)
    def on_confirm_answered(self, cid: str, approved: bool) -> None:
        self._pill_closed_t = time.monotonic()  # at once, on this thread: a click right after is still the answer

        def resolve() -> None:
            fut = self._confirms.get(cid)
            if fut is not None and not fut.done():
                fut.set_result(bool(approved))

        self.loop.call_soon_threadsafe(resolve)

    # ------------------------------------------------------------------ voice

    @Slot()
    def _talks_live(self) -> bool:
        """The talk shortcut starts a conversation (while private mode keeps everything on this PC, only one
        that runs wholly on this PC: otherwise it is held to talk, like "Hold to talk")."""
        return self.settings.interaction == "live" and (not private.local_only() or self._conversation_stays_here())

    def on_talk_pressed(self) -> None:
        if self._talks_live():
            self.on_live_toggle()  # press to start a conversation, press again to end it
        else:
            self._go(self._begin_listen())

    @Slot()
    def on_talk_released(self) -> None:
        if not self._talks_live():
            self._go(self._end_listen())

    # ------------------------------------------------------------------ the live conversation

    @Slot()
    def on_mute_toggle(self) -> None:
        """The mute button: mute or unmute the microphone in the conversation that is on."""
        def toggle() -> None:
            live = self.live
            if live is None or not self.live_running():
                self.bridge.liveMuted.emit(False)
                return
            muted = not live.muted
            live.set_muted(muted)
            self.bridge.liveMuted.emit(muted)

        self.loop.call_soon_threadsafe(toggle)

    def on_camera_off(self) -> None:
        """The camera badge by the orb: stop looking through the camera in the conversation that is on."""
        def off() -> None:
            live = self.live
            if live is None or not self.live_running():
                self.bridge.liveCamera.emit(False)  # nothing to turn off: the badge goes
                return
            asyncio.ensure_future(live.camera_off_by_user())

        self.loop.call_soon_threadsafe(off)

    def live_running(self) -> bool:
        live = self.live
        try:
            return bool(live is not None and live.running)
        except Exception:
            return False

    @Slot()
    def on_live_toggle(self) -> None:
        now = time.monotonic()
        if now - self._live_toggle_t < 0.6:
            return  # a double press, or the shortcut and the button together
        if now - self._pill_closed_t < CONFIRM_GRACE_S:
            # A click meant for the question pill (a second click, or one landing on the orb where the
            # pill just was) must not start or end the conversation. A deliberate press after works.
            log.info("a conversation toggle right after a question was answered was ignored")
            return
        self._live_toggle_t = now
        self._go(self._toggle_live())

    async def _toggle_live(self) -> None:
        assert self._live_lock is not None
        start = self._live_start
        if start is not None and not start.done():
            start.cancel()  # pressed again while it is still connecting: end it before it listens
            # It normally unwinds at once. One stuck in a call that never returns is left behind,
            # so this press still ends it and the next one starts afresh.
            await asyncio.wait({start}, timeout=LIVE_LOCK_WAIT_S)
            if not start.done():
                self._abandon_live("starting")
            return
        lock = self._live_lock
        try:
            await asyncio.wait_for(lock.acquire(), LIVE_LOCK_WAIT_S)
        except asyncio.TimeoutError:
            # The last start or end is stuck: leave that conversation behind. This press ends it
            # (the orb goes off); the next press starts a new one.
            self._abandon_live("starting or ending")
            return
        try:
            if self.live_running():
                await self._stop_live()
            else:
                await self._start_live()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never leave the orb in a state nobody can get out of: log it, let go of the conversation, rest the orb.
            log.exception("starting or ending the conversation failed")
            self._reset_live_after_error()
        finally:
            lock.release()

    def _reset_live_after_error(self) -> None:
        """Something unexpected broke a start or an end: drop the conversation (still asked to stop, within its
        limits), tell the user and put the orb back to rest, so the next press starts afresh."""
        self._live_gen += 1  # whatever it still does no longer owns the orb
        live, self.live = self.live, None
        events, self._live_events = self._live_events, None
        if events is not None:
            events.active = False
        if live is not None:
            stopping = asyncio.ensure_future(within(live.stop("failed"), LIVE_STOP_S))
            stopping.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._clear_pause()
        self.bridge.liveMuted.emit(False)
        self.bridge.pointerRelease.emit()
        self.bridge.notice.emit("error", N_("Something went wrong inside Voxling, so the conversation ended."),
                                N_("Start a new one. The details are in the log file."))
        self._live_failed(N_("Could not start"))

    def _abandon_live(self, what: str) -> None:
        """A conversation did not finish starting or ending in time: drop it and show the orb at rest.

        Its events are muted from now on, a fresh lock lets the next press start a new one, and it
        is still asked to stop (each step of which has its own time limit)."""
        log.warning("the conversation did not finish %s within %.0f s; left behind", what, LIVE_LOCK_WAIT_S)
        pending = self._live_start
        log_stacks(log, "a conversation is stuck", pending if pending is not None and not pending.done() else None)
        self._live_gen += 1
        live, self.live = self.live, None
        events, self._live_events = self._live_events, None
        for muted in (events, self._ending):
            if muted is not None:
                muted.active = False
        self._ending = None
        start, self._live_start = self._live_start, None
        if start is not None and not start.done():
            start.cancel()
        self._live_lock = asyncio.Lock()
        if live is not None:
            stopping = asyncio.ensure_future(within(live.stop("abandoned"), LIVE_STOP_S))
            stopping.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._clear_pause()
        self.bridge.liveMuted.emit(False)
        self.bridge.liveState.emit("off", "")
        self.bridge.pointerRelease.emit()
        private.conversation_ended()
        self.bridge.notice.emit("warn", N_("The conversation stopped responding, so Voxling closed it."),
                                N_("Start a new one. If this keeps happening, restart Voxling."))

    def _app_voice(self) -> Any:
        """The voice on this PC that asks before a risky step (``brain.live.app_voice``)."""
        if sys.platform != "win32":
            return None
        from .brain.live.app_voice import AppVoice

        return AppVoice(self.settings)

    def _live_parts(self) -> tuple[Any, Any, Any, Any, Any]:
        """(backend, microphone, speaker, echo guard, speech detector) for a new conversation."""
        s = self.settings
        if s.vendor() in OFFLINE_VENDORS:
            # The practice conversation: scripted, silent, no key, nothing leaves this PC.
            from .brain.live import fake

            return fake.demo_backend(), fake.FakeMic(), fake.FakeSpeaker(), None, None
        from .brain.live.engines import make_conversation_backend
        from .voice.echo import make_detector, make_echo_parts

        # The engine follows the provider: Gemini Live, OpenAI Realtime, or a saved key of either.
        mic, speaker, echo = make_echo_parts(s)
        return make_conversation_backend(s, self.secrets), mic, speaker, echo, make_detector(s)

    async def _start_live(self) -> None:
        s = self.settings
        if self.brain is None or self.capture is None or self.shell is None:
            self.bridge.notice.emit(
                "error", N_("Voxling could not start its screen and window access."),
                N_("Restart Voxling. The log file has details."),
            )
            return
        if private.local_only() and not self._conversation_stays_here():
            # Private and on this PC only: only a conversation whose every part runs on this PC may start.
            self.bridge.notice.emit(
                "warn", N_("This conversation is private and stays on this PC, so Voxling does not start a "
                           "conversation online."),
                N_("Hold the shortcut to talk, or type your request."),
            )
            self.bridge.liveState.emit("off", "")
            return
        if s.vendor() not in OFFLINE_VENDORS and not s.disclosure_accepted:
            self.bridge.notice.emit(
                "warn",
                N_("Before Voxling can listen and look at your screen, it needs you to accept what it sends to the AI service."),
                N_("Finish setup to continue."),
            )
            self.bridge.showOnboardingRequested.emit()
            return
        if self._conversation_paid() and self._spending_blocked():
            self.bridge.liveState.emit("off", "")
            return
        if self.busy():
            self._emergency_stop(False)
        self._clear_pause()  # a new conversation never starts under an old "Paused"
        self._quiet()
        if self._listening:
            self._listening = False
            await self._discard_recording()
        gen = self._stop_gen
        mine = self._live_gen  # changes if this start is left behind as stuck
        self.bridge.liveState.emit("connecting", "")
        backend = None
        session = None
        events = _SessionEvents(self.events)
        start: asyncio.Future | None = None
        try:
            from .brain.live.session import LiveDeps, LiveSession

            backend, mic, speaker, echo, detector = self._live_parts()
            session = LiveSession(
                LiveDeps(
                    settings=s,
                    backend=backend,
                    mic=mic,
                    speaker=speaker,
                    capture=self.capture,
                    shell=self.shell,
                    elements=self.elements,
                    input_backend=self.input,
                    monitor=self.monitor,
                    gate=self.brain.d.gate,
                    events=events,
                    brain=self.brain,
                    make_provider=self._make_provider,
                    fast_spec=self._fast_spec,
                    decider=self._decider,
                    secrets=self.secrets,
                    echo=echo,
                    detector=detector,
                    share=self.share,
                    app_voice=self._app_voice(),
                )
            )
            ending = self._ending
            if ending is not None:
                ending.active = False  # an older conversation still ending must not touch this one's orb
            self.live = session
            self._live_events = events
            start = asyncio.ensure_future(session.start())
            self._live_start = start  # Esc twice or a second press cancels it while it connects
            try:
                await self._await_start(start)
            finally:
                if self._live_start is start:
                    self._live_start = None
        except _StartTimedOut:
            if mine != self._live_gen:
                return  # left behind meanwhile: a newer press owns the orb
            # Every step inside has its own limit; this catches whatever was not bounded (21 Dec: a setup send).
            self._live_gen += 1  # left behind: whatever it still does no longer owns the orb
            self.live = None
            self._live_events = None
            events.active = False
            if backend is not None:
                closing = asyncio.ensure_future(within(backend.close(), 2.0))
                closing.add_done_callback(lambda t: t.cancelled() or t.exception())
            if session is not None and start is not None:
                start.add_done_callback(lambda t, s=session: self._end_late_start(t, s))
            self._clear_pause()
            self.bridge.notice.emit("error", N_("The conversation could not connect in time."),
                                    N_("Check your internet connection and try again."))
            self._live_failed(CONNECT_LABEL)
            return
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if start is None or not start.cancelled() or (me is not None and me.cancelling()):
                raise  # not ours: the brain loop itself is shutting down
            if mine == self._live_gen:
                self.live = None
                self._live_events = None
            if backend is not None:
                try:
                    await within(backend.close(), 2.0)
                except Exception:
                    log.debug("closing a cancelled connection failed", exc_info=True)
            if mine == self._live_gen:
                self.bridge.liveState.emit("off", "")
            return
        except ProviderError as exc:
            if mine != self._live_gen:
                return  # left behind: a newer press owns the orb
            self.live = None
            self._live_events = None
            log.warning("the conversation could not start: %s%s", getattr(exc, "kind", "") or type(exc).__name__,
                        " (retryable)" if exc.retryable else "")
            self.bridge.notice.emit("error", str(exc), exc.hint)
            self._live_failed(CONNECT_LABEL if exc.retryable else N_("Could not start"))
        except Exception as exc:
            if mine != self._live_gen:
                log.warning("a conversation left behind failed to start: %s", type(exc).__name__)
                return
            self.live = None
            self._live_events = None
            log.exception("the live conversation could not start")
            name = type(exc).__name__
            if name == "MicError":
                self.bridge.notice.emit("error", str(exc)[:200], N_("Check your microphone in Settings > Voice."))
            else:
                self.bridge.notice.emit(
                    "error", fmt("The conversation could not start ({error}).", error=name),
                    N_("The details are in the log file."),
                )
            self._live_failed(N_("Could not start"))
        else:
            if mine != self._live_gen:
                # It was left behind as stuck and started after all: nobody holds it, so it must
                # not stay open (it would keep sending the microphone and the screen).
                events.active = False
                if session is not None:
                    try:
                        await within(session.stop("abandoned"), LIVE_STOP_S)
                    except Exception:
                        log.warning("ending a conversation left behind failed", exc_info=True)
                return
            if gen != self._stop_gen:
                await self._stop_live()  # Esc twice came while it was connecting: it must not stay open

    def _watch_live(self, state: str) -> None:
        """The conversation can end by itself (silence, the time limit, the service closing). Each of its states
        also lets the orb's "Paused" follow the real pause ("continue" said in the conversation resumes it)."""
        if self._touch_paused:
            keeper = keeper_of(self.input)
            if keeper is None or not keeper.paused:
                self._show_unpaused()
        if state == "off" and self.live is not None and not self.live_running():
            self.live = None
            self._live_events = None
            self.bridge.liveMuted.emit(False)
            self.bridge.historyChanged.emit()
            private.conversation_ended()  # it ended by itself: a private one ends with it
            self._clear_pause()

    async def _await_start(self, start: asyncio.Future) -> None:
        """``await start`` for at most ``LIVE_START_S``; past it, log where it waited and raise ``_StartTimedOut``.
        Cancelling the caller cancels the start, as ``await`` does."""
        try:
            done, _ = await asyncio.wait({start}, timeout=LIVE_START_S)
        except asyncio.CancelledError:
            start.cancel()
            raise
        if start in done:
            start.result()  # its error, or CancelledError when a press or Esc twice cancelled it
            return
        log_stacks(log, f"the conversation did not finish starting within {LIVE_START_S:.0f} s", start)
        start.cancel()
        await asyncio.wait({start}, timeout=0.5)  # it unwinds at once, or is left behind
        start.add_done_callback(lambda t: t.cancelled() or t.exception())
        raise _StartTimedOut()

    def _end_late_start(self, start: asyncio.Future, session: Any) -> None:
        """A start that was dropped for taking too long finished after all: nobody holds it, so it must not stay
        open (it would keep sending the microphone and the screen)."""
        if start.cancelled() or start.exception() is not None:
            return
        log.info("a conversation dropped while starting finished late; ending it")
        stopping = asyncio.ensure_future(within(session.stop("abandoned"), LIVE_STOP_S))
        stopping.add_done_callback(lambda t: t.cancelled() or t.exception())

    def _clear_pause(self) -> None:
        """A pause by the user's touch (``win.handback``) belongs to the conversation or task it paused: when that
        ends, or a new one starts, the pause is forgotten and the orb stops showing "Paused". On the brain loop."""
        keeper = keeper_of(self.input)
        if keeper is not None:
            try:
                keeper.forget_pause()
            except Exception:
                log.warning("forgetting a pause failed", exc_info=True)
        self._show_unpaused()

    def _show_unpaused(self) -> None:
        if not self._touch_paused:
            return
        self._touch_paused = False
        working = self.busy() and self._task is not asyncio.current_task()
        self.bridge.companionState.emit("working" if working else "idle", "")

    def _live_failed(self, label: str) -> None:
        self.bridge.liveState.emit("error", label)
        self.loop.call_later(LIVE_ERROR_SHOWN_S,
                             lambda: None if self.live_running() else self.bridge.liveState.emit("off", ""))

    async def _stop_live(self) -> None:
        await self._end_live(*self._detach_live())

    def _detach_live(self) -> tuple[Any, _SessionEvents | None]:
        """Let go of the conversation (cancelling one still connecting): (session, its events)."""
        start = self._live_start
        if start is not None and not start.done():
            start.cancel()  # ending a conversation that is still connecting
        live, self.live = self.live, None
        events, self._live_events = self._live_events, None
        self.bridge.liveMuted.emit(False)  # the next conversation starts listening
        return live, events

    async def _end_live(self, live: Any, events: _SessionEvents | None) -> None:
        """End a conversation already let go of; the orb goes to rest unless a newer one owns it."""
        if live is None:
            return
        mine = self._live_gen
        if events is not None and self.live is not None:
            events.active = False  # a newer conversation is already up: this one's reports are dropped
        self._ending = events  # muted too if this end is left behind as stuck
        try:
            await within(live.stop("ended"), LIVE_STOP_S)
        except TimeoutError:
            # Left behind: what it still reports is dropped, and the orb goes to rest regardless.
            log.warning("ending the conversation took over %.0f s; left behind", LIVE_STOP_S)
            if events is not None:
                events.active = False
        except Exception:
            log.exception("ending the conversation failed")
        finally:
            if self._ending is events:
                self._ending = None
            if self.live is None and not self._private_keep:
                private.conversation_ended()  # a private conversation ends with it (unless always private)
            self._private_keep = False
            if self.live is None:
                self._clear_pause()  # "Paused" never outlives the conversation (a newer one has cleared it already)
        self.bridge.historyChanged.emit()
        if mine != self._live_gen or self.live is not None:
            # This end was left behind as stuck meanwhile, or the user started a new conversation
            # while this one was still ending: the newer one owns the orb.
            return
        self.bridge.liveState.emit("off", "")
        self.bridge.pointerRelease.emit()

    async def _stop_live_locked(self) -> None:
        """End the conversation, after a start or end that is in progress (not for Esc twice, which
        never waits). A start stuck past LIVE_LOCK_WAIT_S is ended without waiting for it."""
        lock = self._live_lock
        if lock is None:
            await self._stop_live()
            return
        try:
            await asyncio.wait_for(lock.acquire(), LIVE_LOCK_WAIT_S)
        except asyncio.TimeoutError:
            await self._stop_live()
            return
        try:
            await self._stop_live()
        finally:
            lock.release()

    async def _begin_listen(self) -> None:
        assert self._voice_lock is not None
        async with self._voice_lock:
            if self._listening:
                return
            self._quiet()
            if self.recorder is None:
                self.bridge.notice.emit("warn", N_("No microphone was found."), N_("Plug one in, or type your request instead."))
                return
            gen = self._stop_gen
            try:
                await asyncio.to_thread(self.recorder.start, self._on_level)
            except Exception as exc:
                log.exception("microphone start failed")
                self.bridge.notice.emit("error", join(N_("The microphone could not be opened."), str(exc)[:160]),
                                        N_("Check Settings > Voice."))
                return
            if gen != self._stop_gen:  # Esc twice while the microphone was opening
                await self._discard_recording()
                return
            self._listening = True
            self._activity += 1
            self.bridge.companionState.emit("listening", "")

    def _on_level(self, level: float) -> None:
        self.bridge.micLevel.emit(float(level))

    async def _discard_recording(self) -> None:
        try:
            # A microphone that does not let go must not hold up starting a conversation.
            await asyncio.wait_for(asyncio.to_thread(getattr(self.recorder, "cancel", None) or self.recorder.stop),
                                   timeout=3.0)
        except Exception:
            pass

    async def _end_listen(self) -> None:
        assert self._voice_lock is not None
        async with self._voice_lock:
            if not self._listening:
                return
            self._listening = False
            gen = self._stop_gen
            try:
                pcm, rate = await asyncio.to_thread(self.recorder.stop)
            except Exception:
                log.exception("microphone stop failed")
                self.bridge.companionState.emit("idle", "")
                return
        await self._transcribe(pcm, rate, gen)

    def _get_stt(self):
        from .voice import make_stt

        s = self.settings
        key = (s.stt, s.provider, s.language, tuple(sorted(s.base_urls.items())))
        stt = self._stt
        if stt is None or self._stt_key != key:
            stt = make_stt(s.stt, s, self.secrets)
            self._stt, self._stt_key = stt, key
        return stt

    def _forget_stt(self) -> None:
        self._stt = None  # on the brain loop, so it never changes under _get_stt

    async def _transcribe(self, pcm: bytes, rate: int, gen: int | None = None) -> None:
        gen = self._stop_gen if gen is None else gen
        if gen != self._stop_gen:
            return  # Esc twice since the user let go: drop what was heard
        if len(pcm) < rate * 2 * 0.25:  # under a quarter of a second: an accidental tap
            self.bridge.companionState.emit("idle", "")
            return
        try:
            from .voice.mic import has_speech, trim_silence

            if not has_speech(pcm, rate):
                self.bridge.companionState.emit("idle", "")
                return
            pcm = trim_silence(pcm, rate) or pcm
        except ImportError:
            pass
        try:
            stt = self._get_stt()
        except Exception as exc:
            log.exception("speech-to-text setup failed")
            stt = None
            self.bridge.notice.emit("error", join(N_("Speech-to-text could not start."), str(exc)[:160]),
                                    N_("Check Settings > Voice."))
        if stt is not None and private.local_only():
            from .voice.stt import runs_here

            if not runs_here(stt):
                self.bridge.notice.emit(
                    "warn", N_("This conversation stays on this PC, and speech is turned into text online."),
                    N_("Type your request, or choose speech to text on this PC in Settings > Voice."))
                self.bridge.companionState.emit("idle", "")
                return
        if stt is None:
            message = N_("Voice is not set up yet.")  # tr: a notice
            try:
                from .voice import stt_status

                message = stt_status(self.settings, self.secrets)[1]
            except Exception:
                pass
            self.bridge.notice.emit("warn", message, N_("Open Settings > Voice, or type your request."))
            self.bridge.companionState.emit("idle", "")
            return
        if gen != self._stop_gen:
            return
        self.bridge.companionState.emit("thinking", N_("Turning speech into text"))
        job = asyncio.ensure_future(stt.transcribe(pcm, rate, self.settings.language or None))
        self._transcribing = job  # Esc twice cancels it
        try:
            text = (await job).strip()
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if not job.cancelled() or (me is not None and me.cancelling()):
                raise
            return  # stopped with Esc twice: nothing heard is acted on
        except ProviderError as exc:
            self.bridge.notice.emit("error", str(exc), exc.hint)
            self.bridge.companionState.emit("error", N_("Could not hear that"))
            self._idle_later()
            return
        except Exception as exc:
            log.exception("transcription failed")
            self.bridge.notice.emit("error", fmt("Speech-to-text failed ({error}).", error=type(exc).__name__),
                                    N_("Try again, or type your request."))
            self.bridge.companionState.emit("error", N_("Could not hear that"))
            self._idle_later()
            return
        finally:
            if self._transcribing is job:
                self._transcribing = None
        if gen != self._stop_gen:
            return
        if not text:
            self.bridge.companionState.emit("idle", "")
            return
        self.bridge.transcript.emit(text, True)
        await self._handle_request(text, gen)

    # ------------------------------------------------------------------ hook callbacks (hook thread: do nothing slow)

    def _hook_escape(self) -> None:
        # Let go of held keys and buttons first, right here on the hook's own thread: the brain loop
        # may be busy or stuck, and a key it holds down must not stay down until it answers.
        # (release_all is safe from any thread and waits at most a moment.)
        if self.input is not None:
            self._release_input()
        try:
            self.loop.call_soon_threadsafe(self._emergency_stop, True)
        except RuntimeError:
            pass  # shutting down

    def _hook_user_input(self, kind: str) -> None:
        self.loop.call_soon_threadsafe(self._user_input, kind)

    def _hook_talk_down(self) -> None:
        self.bridge.talkPressed.emit()

    def _hook_talk_up(self) -> None:
        self.bridge.talkReleased.emit()

    def _hook_panel(self) -> None:
        self.bridge.showPanelRequested.emit()

    def _user_input(self, kind: str) -> None:
        """Your input wins: real mouse or keyboard use while Voxling holds them pauses it until you say
        "continue" (``win.handback``); a Practice run stops on a key press or a click.

        Not while a question pill is open, nor just after it closed: that input is the answer (a click
        on Allow, a key), and answering a question must never cancel the task."""
        if self._confirms or time.monotonic() - self._pill_closed_t < CONFIRM_GRACE_S:
            return
        keeper = keeper_of(self.input)
        if keeper is not None:
            if keeper.user_input(kind):
                self._paused_by_touch(keeper)
            if self.brain is not None and self.busy() and self.brain.user_took_over(kind, real=False):
                if self._task is not None:
                    self._task.cancel()  # a Practice run: nothing real was posted, so it simply stops
                self.bridge.companionState.emit("paused", N_("You took over"))
                self._idle_later(2.5)
            return
        if self.live_running():
            try:
                if self.live.user_took_over():
                    self.bridge.companionState.emit("paused", N_("You took over"))
                    self._idle_later(2.5)
            except Exception:
                log.exception("live user_took_over failed")
        if self.brain is None or not self.busy():
            return
        if self.brain.user_took_over(kind):
            if self._task is not None:
                self._task.cancel()
            self.bridge.companionState.emit("paused", N_("You took over"))
            self._idle_later(2.5)

    def _paused_by_touch(self, keeper: Any) -> None:
        """The user's touch paused Voxling: say so once (the conversation's own voice says it in a conversation)."""
        from .win.handback import PAUSED_KEYS, PAUSED_MOUSE

        message = PAUSED_KEYS if keeper.pause_kind == "keys" else PAUSED_MOUSE
        self._touch_paused = True  # cleared when they say continue, or when the conversation or task ends
        self.bridge.companionState.emit("paused", N_("Paused"))
        if self.live_running():
            self.bridge.bubble.emit(message, 8000)
            try:
                self.live.user_paused(message)
            except Exception:
                log.exception("telling the conversation about the pause failed")
        else:
            self.events.say(message)  # the bubble and the spoken line, once

    def _answer_pause(self, text: str) -> bool:
        """While the user's touch has Voxling paused: "continue" goes on; anything else ends the paused work
        (and is then handled as usual). True when the line was only the "continue"."""
        keeper = keeper_of(self.input)
        if keeper is None or not keeper.paused:
            return False
        from .win.handback import RESUMED, is_filler, is_resume

        if is_resume(text):
            keeper.resume()
            self.bridge.bubble.emit(RESUMED, 2500)
            self._touch_paused = False
            self.bridge.companionState.emit("working" if self.busy() else "idle", "")
            return True
        if not is_filler(text):
            keeper.abandon()
        return False

    # ------------------------------------------------------------------ settings

    @Slot(str)
    def on_mode_selected(self, mode: str) -> None:
        from .core.types import MODES

        if mode not in MODES:
            return
        if mode == "drive" and not self.settings.drive_allowed:
            # The panel asks for consent before it sends this; never trust that alone.
            self.bridge.notice.emit(
                "warn", N_("Voxling cannot use your mouse until you allow it."), N_("Turn it on in Settings > Safety.")
            )
            self.bridge.modeChanged.emit(self.settings.mode)
            return
        self.settings.mode = mode
        if threading.current_thread() is self._thread:
            # Asked for in the conversation, on the brain loop: the file write must not hold it up.
            self.loop.run_in_executor(None, self._save_settings_quietly)
        else:
            self._save_settings_quietly()
        self.bridge.modeChanged.emit(mode)
        live = self.live  # read once: the conversation can end on the brain loop meanwhile
        try:
            running = bool(live is not None and live.running)
        except Exception:
            running = False
        if running:
            # The live model's instructions name the mode it started in; tell it.
            meaning = {
                "dry-run": "Practice: act only shows what would happen; the screen does not change",
                "background": "In the background: act works inside apps through accessibility",
                "drive": "Use my mouse: act moves the real mouse and types",
                "guide": "Show me how: act is refused; point at things with draw and explain",
            }[mode]
            # This slot runs on the UI thread; the session lives on the brain loop.
            self.loop.call_soon_threadsafe(live.note, f"[Voxling] The user switched the mode to {meaning}.")

    # ------------------------------------------------------------------ private conversations

    def local_ai_ready(self) -> bool:
        """An AI on this PC is set up, so a private conversation can stay on this PC."""
        return self._local_model_selected()

    @Slot(str)
    def on_private_requested(self, what: str) -> None:
        """The tray, the panel's shield or Settings: "on", "local", "off" or "toggle"."""
        self.loop.call_soon_threadsafe(self._set_private, what)

    def _set_private(self, what: str) -> None:
        if what == "toggle":
            what = "off" if private.active() else ("local" if self.settings.private_local else "on")
        if what == "off":
            private.end()
            self.bridge.bubble.emit(N_("Private mode is off."), 5000)
            return
        if what == "online":  # "on this PC only" off: still private, online services allowed again
            if private.local_only():
                private.start(local=False)
            else:
                self.bridge.bubble.emit(N_("\"On this PC only\" is already off."), 5000)
            return
        if what == "local" and not self.local_ai_ready():
            self.bridge.notice.emit(
                "warn", N_("To keep a conversation on this PC, Voxling needs an AI on this PC. None is set up yet."),
                N_("The open models guide shows how to set one up for free."))
            self.bridge.showOpenModelsRequested.emit()
            return
        private.start(local=what == "local")

    def _allow_all_said(self, what: str) -> None:
        """"offer": show the Allow everything warning (voice never turns it on); "off": turn it off."""
        if what == "off":
            if allow_all.active(self.settings):
                self.settings.allow_all = allow_all.OFF
                self._apply_allow_all()
                self.bridge.settingsSaved.emit()  # saved, and every window shows it off
            self.bridge.bubble.emit(N_("Voxling asks before risky actions again."), 5000)
            return
        if allow_all.active(self.settings):
            self.bridge.bubble.emit(N_("Allow everything is already on. Turn it off from the tray menu."), 6000)
            return
        log.info("Allow everything was asked for by voice or text: its warning is shown")
        self.bridge.allowAllOffered.emit()

    def _apply_allow_all(self) -> None:
        """The gate follows Allow everything at once (a running task holds the same gate); every window's
        badge follows it."""
        s = self.settings
        gate = getattr(getattr(self.brain, "d", None), "gate", None)
        if gate is not None and hasattr(gate, "allow_all"):
            gate.allow_all = allow_all.active(s)
        if s.allow_all != self._allow_all_seen:
            log.info("Allow everything: %s", s.allow_all)
            self._allow_all_seen = s.allow_all
            self.bridge.allowAllChanged.emit(s.allow_all)

    def _apply_private_setting(self, *, quiet: bool = False) -> None:
        s = self.settings
        was_always = private.always()
        self._private_quiet = quiet
        try:
            private.set_always(bool(s.private_always), local=bool(s.private_local) and self.local_ai_ready())
        finally:
            self._private_quiet = False
        if was_always and not s.private_always and not self._private_used and not self.live_running():
            private.end()  # no conversation is under way: "every conversation private" off means off now

    def _private_line(self, local: bool) -> str:
        """The one line that says what private mode does and does not do."""
        if local:
            return private.LOCAL_LINE
        return private.CLOUD_LINE

    def _on_private_changed(self, active: bool, local: bool) -> None:
        """Any thread: private mode started, changed or ended."""
        self.bridge.privateChanged.emit(active, local)
        if not active:
            self._private_used = False
            return
        if not self._private_quiet:
            hint = "" if local or not self.local_ai_ready() else N_(
                "To keep it off the internet too, choose Private and on this PC only.")
            self.bridge.notice.emit("info", self._private_line(local), hint)
        if local and self.live is not None and not self._live_stays_here():
            # The conversation that is on goes online: it ends here, and the next request stays on this PC.
            self._private_keep = True  # ending it does not end private mode
            try:
                self.loop.call_soon_threadsafe(lambda: self._go(self._stop_live_locked()))
            except RuntimeError:
                pass

    def _private_idle_later(self) -> None:
        """A typed or hold-to-talk private conversation ends PRIVATE_IDLE_S after its last request."""
        seq = self._private_seq

        def maybe() -> None:
            if seq == self._private_seq and not self.busy() and not self.live_running() and private.active():
                log.info("the private conversation ended after %.0f s without a request", PRIVATE_IDLE_S)
                private.conversation_ended()

        try:
            self.loop.call_soon_threadsafe(lambda: self.loop.call_later(PRIVATE_IDLE_S, maybe))
        except RuntimeError:
            pass

    def _forget_private(self) -> None:
        """The private conversation ended: what it kept in memory goes (earlier requests, a pending question)."""
        self._memory.clear()
        self._memory_owner = None
        self._pending_question = None
        self._question_owner = None
        self._instant_state = None
        self._private_used = False
        # How to undo the last private job goes too, with the Office copies kept for it on disk.
        from .brain.undo import JOURNAL

        JOURNAL.clear()

    def _save_settings_quietly(self) -> None:
        try:
            save_settings(self.settings)
        except OSError:
            log.warning("the settings could not be saved", exc_info=True)

    @Slot()
    def on_settings_saved(self) -> None:
        s = self.settings
        service.configure(service.own_settings(s))
        if s.drive_fallback != self._drive_fallback_seen or not s.drive_allowed:
            from .brain.executor import forget_session_approvals

            forget_session_approvals()  # a changed answer to "may Voxling use the mouse?" starts over
        self._drive_fallback_seen = s.drive_fallback
        try:
            save_settings(s)
        except OSError as exc:
            self.bridge.notice.emit("error", fmt("Settings could not be saved ({error}).", error=str(exc)), "")
        if self.monitor is not None:
            try:
                self.monitor.set_hotkeys(s.hotkey_talk, s.hotkey_panel)
            except Exception as exc:
                self.bridge.notice.emit("warn", fmt("That shortcut could not be used ({error}).", error=str(exc)[:100]),
                                        N_("Pick another in Settings > Shortcuts."))
        if self.brain is not None:
            try:
                gate = getattr(self.brain.d, "gate", None)
                if gate is not None and hasattr(gate, "confirmations"):
                    # Updated in place: a running task and a running conversation hold this same
                    # object, so the change applies to every step that runs after the save.
                    gate.confirmations = bool(s.confirmations)
                    gate.allow_all = allow_all.active(s)
                else:
                    self.brain.d.gate = self._make_gate()
            except Exception:
                log.exception("gate rebuild failed")
        self._apply_allow_all()
        self._quiet()
        old_tts = self.tts
        fresh = self._try(N_("Spoken replies"), self._make_tts)
        if fresh is not None:
            self.tts = fresh
            close = getattr(old_tts, "close", None)
            if close is not None and old_tts is not fresh:
                try:
                    close()
                except Exception:
                    log.exception("closing the old voice failed")
        try:
            self.loop.call_soon_threadsafe(self._forget_stt)  # a new key or voice applies to the next recording
        except RuntimeError:
            self._stt = None  # the brain loop is not running
        if (bool(s.private_always), bool(s.private_local)) != self._private_setting_seen:
            self._private_setting_seen = (bool(s.private_always), bool(s.private_local))
            self._apply_private_setting(quiet=not s.private_always)
        if self.live is not None and self._local_model_selected() and not self._live_through_own_model():
            # The user just chose a model on this PC: stop sending their voice and screen to the online service.
            self.bridge.notice.emit(
                "info", N_("The conversation ended because you picked an AI on this PC."),
                N_("Start a new conversation to talk with it."),
            )
            self._go(self._stop_live_locked())
        try:
            from .ui import motion

            motion.set_preference(s.motion)
        except Exception:
            log.debug("motion preference not applied", exc_info=True)
        self.bridge.settingsChanged.emit()
        self.bridge.modeChanged.emit(s.mode)

    @Slot(str, str, str)
    def on_key_check(self, vendor: str, model: str, key: str) -> None:
        self._go(self._key_check(vendor, model, key))

    async def _key_check(self, vendor: str, model: str, key: str) -> None:
        provider = None
        # A person's own key is checked at its own service, also while a Voxling key is saved.
        own, own_keys = service.own_settings(self.settings), service.own_secrets(self.secrets)
        try:
            if vendor == VOXLING:  # Voxling's service knows the key and its plan; no model is asked
                message = await asyncio.to_thread(service.check_key, key.strip() or voxling_key(own_keys))
                self.bridge.keyCheckResult.emit(vendor, True, str(message))
                return
            if service.is_voxling_key(key):  # it goes to no other service, not even to be checked
                self.bridge.keyCheckResult.emit(vendor, False, service.MISPLACED)
                return
            from .brain.providers import info, make_provider

            row = info(vendor)
            spec = f"{vendor}:{model or (row.default_model if row else '')}"
            secrets = _KeyOverlay(own_keys, row.key_name if row else vendor, key.strip())
            provider = make_provider(spec, own, secrets)
            ok, message = await asyncio.wait_for(provider.check(), timeout=30)
        except ProviderError as exc:
            english = f"{exc} {exc.hint}".strip()
            both = join(str(exc), exc.hint)  # the error and what to do, each translated on its own
            ok, message = False, (both if both == english else english)
        except asyncio.TimeoutError:
            ok, message = False, N_("The provider did not answer in time.")  # tr: the result of checking a key
        except Exception as exc:
            log.exception("key check failed")
            ok, message = False, fmt("The check could not run ({error}).", error=type(exc).__name__)  # tr: the result of checking a key
        finally:
            if provider is not None:
                try:
                    await provider.aclose()
                except Exception:
                    pass
        self.bridge.keyCheckResult.emit(vendor, bool(ok), str(message))

    @Slot(str, str)
    def on_models_requested(self, vendor: str, key: str) -> None:
        self._go(self._models(vendor, key))

    async def _models(self, vendor: str, key: str) -> None:
        models: list[str] = []
        try:
            from .brain.providers import list_models

            if service.is_voxling_key(key):
                key = ""
            models = await asyncio.wait_for(list_models(vendor, service.own_settings(self.settings),
                                                        service.own_secrets(self.secrets), key.strip()), timeout=20)
        except Exception:
            log.warning("model list failed", exc_info=True)
        self.bridge.modelsResult.emit(vendor, list(models))
