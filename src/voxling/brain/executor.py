"""Carries out one command in the current mode.

    dry-run     plan the input, show where it would land, post nothing
    background  act through UI Automation, never touching the pointer
    drive       real mouse and keyboard through SendInput
    guide       overlay only; every acting verb is refused

A ``do`` line runs a background skill through the ``SkillRunner`` instead
(``voxling.skills.runner``): the gate lets it through, and the runner applies the
mode and the skill's own risk, asking through ``events.confirm``.

Every acting command passes the safety gate first. A Background step that
truly needs the pointer or keyboard falls back to Drive according to
``settings.drive_fallback`` (ask, always, never).
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import sys
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Protocol

from ..core.commands import MOUSE, is_paste
from ..core.config import Settings
from ..core.keys import base_modifier
from ..core.safety import (COPY_ONLY_REFUSAL, asks_only_to_copy, in_terminal, opening, opens_remote, pastes,
                           unsent_after_enter)
from ..core.types import (
    INK_VERBS,
    ActionResult,
    Command,
    CommandError,
    Element,
    ElementTable,
    Frame,
    InputBlocked,
    InputEvent,
    Verdict,
    WindowInfo,
)

from ..core.text import N_, fmt, join
from ..win.handback import PAUSE_ABANDONED, PAUSED_STEP, PAUSED_WAITING, keeper_of

# The character a key types with Shift on a US keyboard ("shift+;" is ":").
_SHIFTED = dict(zip("`1234567890-=[]\\;',./", '~!@#$%^&*()_+{}|:"<>?'))

log = logging.getLogger("voxling.executor")

KEYBOARD_VERBS = frozenset({"type", "press", "hold", "release"})
# Verbs whose input lands at a point on the screen (judged by the window there, not the one in front).
_LANDING_VERBS = frozenset({"click", "double", "drag", "scroll", "focus", "hold", "release"})
POINTER_VERBS = frozenset({"click", "double", "move", "drag", "scroll", "focus", "type"})


class BrainEvents(Protocol):
    """How the brain reaches the user. Implemented by the controller."""

    def state(self, state: str, label: str = "") -> None: ...

    def target(self, x: int, y: int, label: str) -> None: ...

    def release(self) -> None: ...

    def ink(self, shape: str, params: list[int], ttl_ms: int) -> None: ...

    def ink_clear(self) -> None: ...

    def say(self, text: str) -> None: ...

    def task(self, view: dict) -> None: ...

    def notice(self, level: str, message: str, hint: str = "") -> None: ...

    async def confirm(self, request: dict) -> bool: ...


@dataclass
class TurnContext:
    """What a command needs to know about the moment it runs in."""

    mode: str
    frame: Frame | None = None
    table: ElementTable | None = None
    window: WindowInfo | None = None
    recent_text: str = ""  # text typed so far in this task (the gate uses it)
    focus_now: Element | None = None  # the control with the keyboard, as read once the window was in front
    # The user already allowed the real mouse/keyboard for the step running now. Set by
    # whoever ran the confirmation for that one step; it never carries over to the next step.
    drive_ok: bool = False
    secure_target: bool = False  # the last command acted on a password field
    user_directed: bool = False  # an instant command: input the user literally asked for
    acted: bool = False  # something on the computer was changed
    posted_input: bool = False  # real input was injected (arms "your input wins")
    activated: bool = False  # the target window was brought forward this turn
    should_stop: Callable[[], bool] = lambda: False
    # The last ``do`` line: the SkillRunner's result (for the planner's next turn), and whether a
    # skill really ran (it changes the computer without the screen showing it: no done-check).
    skill_out: dict | None = None
    skill_ran: bool = False
    proof: Any = None  # brain.evidence.Proof: the job's changes and what confirmed them (the loop keeps it)
    # The user's request this command serves ("copy the install command"), and whether something was copied
    # for it already: a request only to copy never types or pastes anywhere (``core.safety.asks_only_to_copy``).
    request: str = ""
    copied: bool = False
    # Files a skill saved somewhere else than its call said, as (asked, saved): ``core.save_place.true_place``.
    elsewhere: list[tuple[str, str]] = field(default_factory=list)
    # While the user's touch has paused Voxling (``win.handback``): True, a step waits for "continue" (a
    # typed task, a screen job); False, it returns "paused" at once (the live model hears the user itself).
    wait_on_pause: bool = True
    # What is typed REPLACES what the focused field holds: the field's text was selected just before (a screen job
    # that types over a field). Without it, text set through the app is put after what the field holds, selection or
    # not ("lighthouselighthouse", 31 Dec 2026).
    over: bool = False
    # A screen job asks once for the whole job, with its own title; the yes is noted here for it.
    drive_label: str = ""
    drive_granted: bool = False
    # A screen job's one yes for one action (``core.consent.Consent``): a question it already answered is not asked
    # again. None: every step that needs a yes asks (the live model's own steps, typed tasks).
    consent: Any = None
    judged_apps: frozenset[str] = frozenset()  # the apps this command was judged for (Settings > Apps): see ``_covered``
    pointer_at: tuple[int, int] | None = None  # where the pointer was when a click with no target of its own was asked about


def _lock_workstation() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return bool(ctypes.windll.user32.LockWorkStation())


def _ok(via: str, detail: str = "") -> ActionResult:
    return ActionResult(ok=True, via=via, detail=detail)


def _page(ctx: Any) -> list | None:
    """The controls of the window as this turn read them, for the gate's rules about a calendar's guests."""
    table = getattr(ctx, "table", None)
    return list(table.elements) if table is not None else None


def _fail(error: str, detail: str) -> ActionResult:
    return ActionResult(ok=False, error=error, detail=detail)


def _short_name(text: str, limit: int = 90) -> str:
    text = " ".join(str(text or "").split()).replace('"', "'")
    return text if len(text) <= limit else text[: limit - 1].rstrip(" ,") + "…"


def _foreground_is(hwnd: int) -> bool:
    """True when ``hwnd`` (or a window it owns, such as its dialog) is the real foreground window."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg:
            return False
        if fg == hwnd:
            return True
        ga_root, ga_rootowner = 2, 3
        return any(int(user32.GetAncestor(fg, how) or 0) == hwnd for how in (ga_root, ga_rootowner))
    except Exception:
        return False


NOT_IN_FRONT = N_("Voxling could not bring that window to the front, so it did not click or type anything. "
                   "Click the window once, then ask again.")  # tr: why a step did not work, shown under the step
FRONT_CHANGED = N_("Another window came to the front, so Voxling stopped before clicking or typing in the wrong "
                   "place.")  # tr: why a step did not work, shown under the step
MOVED = N_("The window moved or closed while Voxling waited for your answer, so it did not click the old "
           "spot.")  # tr: why a step did not work, shown under the step
OWN_WINDOW_IN_THE_WAY = N_("One of Voxling's own windows covers that spot, so Voxling did not click there.")  # tr: why a step did not work, shown under the step
ADMIN_WINDOW_IN_THE_WAY = N_("A window that runs as administrator covers that spot, so Voxling did not click "
                             "there.")  # tr: why a step did not work, shown under the step
NEVER_DRIVE = N_("This step needs your mouse or keyboard, and Voxling is set never to use them. "
                 "You can change this in Settings > Safety.")  # tr: why a step did not work, shown under the step
UNCHECKED = N_("Voxling could not check this step for safety, so it did not do it.")  # tr: why a step did not work, shown under the step
PRACTICE_STEP = N_("Practice: this step was not carried out.")  # tr: a practice run: nothing was clicked or typed


class _Session:
    """Approvals that last until Voxling closes (shared by the typed path and conversations)."""

    mouse_ok = False  # the user allowed the mouse and keyboard once, with drive_fallback "session"


SESSION = _Session()
# Set while ``Executor.run`` runs one command: a step that skipped its question (Allow everything) notes it here.
_UNASKED: contextvars.ContextVar[list | None] = contextvars.ContextVar("voxling_step_unasked", default=None)


def _skipped_question() -> None:
    held = _UNASKED.get()
    if held is not None:
        held.append(True)


def _guests_yes(verdict: Any) -> None:
    """The user said yes to a step the gate asked about: when the question was about an event's guests
    (``core.guest_field.question``), that page and those guests are covered, and the calendar's own question after
    Save is not asked about again."""
    from ..core import guest_field

    guest_field.yes(getattr(verdict, "reason", ""))


def forget_session_approvals() -> None:
    """Esc twice (or a change of the setting): the next step that needs the mouse asks again."""
    SESSION.mouse_ok = False


GUIDE_REFUSAL = ("The mode is Show me how, where Voxling never acts. Use point, circle, arrow or highlight to "
                 "show the user, and tell them they can switch to In the background if they want it done for them.")  # for the model
NO_KILL_SWITCH = N_("The stop shortcut (Esc twice) is not working, so Voxling will not use your mouse or keyboard. "
                    "Restart Voxling, or let it work in the background.")  # tr: why a step did not work, shown under the step


def choose_click_action(element: Element, double: bool = False) -> str | None:
    """Which UI Automation action stands in for a left click on this element."""
    a = element.actions
    if element.role == "checkbox" and "toggle" in a:
        return "toggle"
    if double:
        # Double-click opens rows and files: only Invoke means that.
        return "invoke" if "invoke" in a else None
    if element.role in ("field", "document"):
        # A click into a text box puts the keyboard there. Some toolkits (Qt) also offer an "invoke" on a text box
        # that does nothing: taken for the click, the box never got the focus and what was typed next went nowhere
        # (seen on the benchmark's forms, 24 Dec 2026).
        return "focus" if "focus" in a else None
    if element.role in ("radio", "tab", "row", "cell") and "select" in a:
        return "select"
    if "invoke" in a:
        return "invoke"
    if "select" in a:
        return "select"
    if "toggle" in a:
        return "toggle"
    if "expand" in a:
        return "expand"
    if element.role in ("field", "combobox", "document") and "focus" in a:
        return "focus"
    return None


def _clipboard_number(cmd: Command, ctx: TurnContext) -> int:
    """The clipboard's change number before a Ctrl+C or a Copy click (0 for any other command)."""
    try:
        if cmd.verb in ("press", "click", "double") and Executor._copies(cmd, ctx):
            from ..skills import clipboard

            return clipboard.SEQUENCE()
    except Exception:  # noqa: BLE001 - never stop an action for this
        log.debug("clipboard number failed", exc_info=True)
    return 0


def _own_copy(before: int, private: bool = False) -> None:
    """What that copy put on the clipboard is Voxling's own: reading it back asks nothing (clipboard.read), unless
    it is ``private``: a password, a code, a key."""
    try:
        if before:
            from ..skills import clipboard

            clipboard.note_copy_keys(before, private=private)
    except Exception:  # noqa: BLE001
        log.debug("noting Voxling's own copy failed", exc_info=True)


class Executor:
    def __init__(
        self,
        *,
        settings: Settings,
        capture: Any,
        elements: Any,
        shell: Any,
        input_backend: Any,
        monitor: Any,
        gate: Any,
        events: BrainEvents,
        skills: Any = None,
        secrets: Any = None,
    ):
        self.settings = settings
        self.capture = capture
        self.elements = elements
        self.shell = shell
        self.input = input_backend
        self.monitor = monitor
        self.gate = gate
        self.events = events
        self._moved_seq: int | None = None  # the picture (Frame.seq) whose window moved while a question was open
        self.waited = 0.0  # seconds spent waiting for the user: their answers, and a pause until they say continue
        self._skills = skills  # a voxling.skills.runner.SkillRunner; made on first use when None
        self._secrets = secrets

    @property
    def skills(self) -> Any:
        if self._skills is None:
            from ..skills.runner import SkillRunner

            self._skills = SkillRunner(self.settings, self._secrets, self.events, self.gate)
        return self._skills

    # ------------------------------------------------------------------ entry

    async def run(self, cmd: Command, ctx: TurnContext) -> ActionResult:
        unasked: list = []
        token = _UNASKED.set(unasked)
        try:
            before = _clipboard_number(cmd, ctx)
            private = bool(before) and await self._copies_secret(cmd, ctx)
            result = await self._run(cmd, ctx)
            if result.ok and result.via not in ("dry-run", "noop", "overlay") and self._copies(cmd, ctx):
                ctx.copied = True
                _own_copy(before, private)
            if unasked and result.ok and result.via not in ("dry-run", "noop", "overlay"):
                result = replace(result, unasked=True)  # done without its question: the receipt says so
            return result
        except CommandError as exc:
            return _fail("bad_command", str(exc))
        except InputBlocked as exc:
            # Windows refused part of the input: never leave a key or button it did take held down.
            release = getattr(self.input, "release_all", None)
            if release is not None:
                try:
                    await asyncio.to_thread(release)
                except Exception:
                    log.warning("release_all after blocked input failed", exc_info=True)
            return _fail("elevated_window", str(exc) or N_("Windows blocked the input. The app may be running as administrator."))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a backend bug must not kill the task loop
            log.exception("command failed: %s", cmd.verb)
            return _fail("failed", f"{type(exc).__name__}: {exc}"[:200])
        finally:
            _UNASKED.reset(token)

    async def _run(self, cmd: Command, ctx: TurnContext) -> ActionResult:
        from ..core.commands import describe
        from ..core.plan import target_point

        verb = cmd.verb
        ctx.pointer_at = None
        element = await self._resolve_element(cmd, ctx)
        ctx.secure_target = bool(element is not None and element.secure)
        if verb == "type" and ctx.secure_target:
            from ..core.redact import remember_secret

            remember_secret(cmd.text)  # a password: scrubbed from history, logs and errors from now on
        if cmd.n is not None and element is None:
            return _fail("no_element", f"There is no element #{cmd.n} in the current list.")

        if verb == "say":
            self.events.say(cmd.text)
            return _ok("overlay")
        if verb in ("done", "ask"):
            return _ok("noop")
        if verb == "wait":
            await asyncio.sleep(max(0, min(cmd.ms, 10_000)) / 1000)
            return _ok("noop")
        if verb in INK_VERBS:
            return await self._ink(cmd, ctx, element)

        # ---- an acting verb: gate first, in the mode the user has chosen by now
        self._follow_mode(ctx)
        acting = ctx.mode in ("background", "drive")
        # What the command really lands on when it names no element: the element under the pointer for
        # a bare click or a held button, the focused control for Enter or Space.
        seen = element if element is not None or not acting else await self._implicit_element(cmd, ctx)
        # Typing, pasting or Enter into a terminal built into another app (an editor's, the Claude app's) is
        # running a command: the focused control says so (xterm.js and the like), the window alone does not.
        terminal = acting and self._puts_text(cmd) and await self._focus_terminal(ctx)
        if acting and self._copy_only_refuses(cmd, ctx, seen, bool(terminal)):
            return _fail("denied", COPY_ONLY_REFUSAL)
        # An open target is judged by what it resolves to ("Command Prompt" is cmd.exe), and exactly
        # that is launched. A share on another computer is looked up only after the user's yes.
        resolved, link, looked_up = None, "", False
        if verb == "open" and acting and not opens_remote(cmd.text):
            resolved, link, looked_up = await self._look_up(cmd.text)
        point = None
        try:
            point = target_point(cmd, ctx.frame, ctx.table)
        except CommandError:
            point = None
        lands, target = await self._landing(cmd, point)
        verdict = self.gate.check(
            cmd, mode=ctx.mode, element=seen, window=ctx.window, recent_text=ctx.recent_text,
            held=self._held(), resolved=resolved, link=link, point=lands, target=target, terminal=terminal,
            page=await self._calendar_page(ctx) if acting else _page(ctx),
            opens=await self._what_opens(cmd, ctx, seen, bool(terminal)) if acting else None,
        )
        verdict = await self._drag_end(cmd, ctx, verdict, lands, target)
        if acting and verb in ("open", "do"):
            verdict = self._carries_text(cmd, ctx, verdict)
        if verdict.decision == "deny":
            return _fail("denied", verdict.reason or N_("Voxling does not do that."))
        if acting:
            held = await self._pause_gate(ctx)  # the user's touch paused Voxling: nothing goes on until "continue"
            if held is not None:
                return held
        if verb == "do":
            return await self._skill(cmd, ctx)
        if getattr(verdict, "waived", False):
            _skipped_question()
        label = describe(cmd, seen)
        if acting and cmd.has_point and ctx.frame is not None and ctx.frame.seq == self._moved_seq:
            return _fail("stale_element", MOVED)  # these are places in a picture from before the window moved
        if verdict.decision == "confirm" and ctx.mode != "dry-run" and not self._answered(ctx, verdict, seen):
            asked = verdict.ask or self._risk_title(ctx, verdict.risk, label, seen)
            approved, moved = await self.ask(
                {
                    "kind": "risk",
                    "title": asked,
                    "risk": verdict.risk,
                    "secure": bool(ctx.secure_target or (seen is not None and seen.secure)),
                    "detail": verdict.reason,
                    "x": point[0] if point else None,
                    "y": point[1] if point else None,
                }, cmd, ctx, seen, point,
            )
            if not approved:
                return _fail("cancelled", N_("You did not allow this step."))
            _guests_yes(verdict)
            if ctx.consent is not None:
                ctx.consent.give(verdict.risk, f"{asked} {verdict.reason}")
            if moved is not None:
                return moved
        self._follow_mode(ctx)  # the user may have switched to Practice or "Show me how" while we waited
        if point is not None:
            self.events.target(point[0], point[1], label)

        if ctx.mode == "guide":
            return _fail("refused", GUIDE_REFUSAL)

        if ctx.mode == "dry-run":
            return await self._dry_run(cmd, ctx)

        if verb == "press" and set(cmd.keys or ()) == {"win", "l"}:
            # Windows ignores an injected Win+L, so lock the PC the documented way.
            locked = await asyncio.to_thread(_lock_workstation)
            if locked:
                ctx.acted = True
                return _ok("system", N_("Locked the PC."))
            return _fail("failed", N_("Windows did not lock the PC."))

        if verb == "open":
            return await self._open(cmd, ctx, resolved, link, looked_up)

        # An instant command is the input the user asked for, so it needs no "may I use the mouse"
        # question; but "never use them" still means never.
        if ctx.mode == "background" and (not ctx.user_directed or self.settings.drive_fallback == "never"):
            result = await self._background(cmd, ctx, element)
            if result.ok:
                ctx.acted = True
                self._note_text(cmd, ctx, self._held(), seen)
                return result
            if result.error != "needs_drive":
                ctx.acted = ctx.acted or result.sent  # it raised, but may have worked: the screen is read afresh
                return result
            allowed = await self._allow_drive(cmd, ctx, label, point, result.detail, seen)
            if allowed is not True:
                return allowed
        elif ctx.mode == "drive" and self._uia_first(cmd, element):
            # Prefer no mouse: a left click, a scroll or a focus that UI Automation can do leaves the user's
            # pointer where it is. Anything it cannot do (or does not confirm) goes through the real mouse.
            result = await self._background(cmd, ctx, element)
            if result.ok or result.sent:  # it raised, but may have worked: a real click now could be a second one
                ctx.acted = True
                return result
        return await self._drive(cmd, ctx, element, seen=seen, verdict=verdict)

    # ------------------------------------------------------------------ asking, and looking again after a yes

    def _answered(self, ctx: TurnContext, verdict: Verdict, seen: Element | None) -> bool:
        """Did the user's yes earlier in this screen job already answer this question (``core.consent``)?"""
        if ctx.consent is None or not verdict.risk:
            return False
        return bool(ctx.consent.covers(
            verdict.risk, seen.name if seen is not None else "", seen.role if seen is not None else "button",
            around=" ".join(e.name for e in ctx.table.elements if e.name) if ctx.table is not None else "",
            strict=self.asks_each_time(ctx)))

    def asks_each_time(self, ctx: TurnContext) -> bool:
        """Settings > Apps says "Ask first" for the window's app: the user's own rule, asked about every step."""
        access = getattr(self.gate, "access", None)
        if access is None or ctx.window is None:
            return False
        try:
            from ..core.access import ASK

            return access.level(ctx.window.app) == ASK
        except Exception:  # noqa: BLE001 - a check that fails asks
            return True

    @staticmethod
    def _risk_title(ctx: TurnContext, risk: str, label: str, seen: Element | None) -> str:
        """The question's title: what will go ('Delete "dummy event, 10:00 PM to 10:30 PM"') when the screen job
        knows it, else the step itself ('Click "Delete"')."""
        if ctx.consent is None or risk != "delete":
            return label
        thing = ctx.consent.named(seen.name if seen is not None else "", seen.role if seen is not None else "button")
        return fmt('Delete "{what}"', what=_short_name(thing)) if thing else label  # tr: a question's title: may Voxling delete this? {what} is its name on the screen

    async def _yes(self, request: dict) -> bool:
        """The user's answer. The time it took is theirs: a screen job's time limit leaves it out (``waited``)."""
        started = time.monotonic()
        try:
            return bool(await self.events.confirm(request))
        finally:
            self.waited += time.monotonic() - started

    async def ask(self, request: dict, cmd: Command | None, ctx: TurnContext, seen: Element | None = None,
                  point: tuple[int, int] | None = None) -> tuple[bool, ActionResult | None]:
        """Ask the user: (did they say yes, why the step can't go on as it was). A question can stay open for a
        minute, and what the step points at may have moved or closed meanwhile: a place on the screen is only
        used again when the window there is the same one, in the same spot."""
        at_pointer = cmd is not None and self._at_pointer(cmd)
        if at_pointer and point is None and self.capture is not None:
            try:
                pos = await asyncio.to_thread(self.capture.cursor_pos)
                point = (int(pos[0]), int(pos[1])) if pos else None
            except Exception:  # noqa: BLE001
                point = None
            ctx.pointer_at = point  # the user's own click on "Allow" moves it
        places = cmd is not None and (cmd.has_point or at_pointer)
        front, under = await self._window_spot(ctx), await self._window_under(point if places else None)
        # A control that can't be read even now (a slow app, a page still growing) says nothing after the yes either.
        there = places and seen is not None and await self._is_current(seen)
        if not await self._yes(request):
            return False, None
        if front is not None and await self._window_spot(ctx) != front:
            self._moved_seq = ctx.frame.seq if ctx.frame is not None else None  # the rest of these lines too
            if places:
                return True, _fail("stale_element", MOVED)
        if places and await self._window_under(point) != under:
            return True, _fail("stale_element", MOVED)
        if there and not await self._is_current(seen):
            return True, _fail("stale_element", N_("The screen changed and that element is gone or has moved."))
        return True, None

    @staticmethod
    def _at_pointer(cmd: Command) -> bool:
        """A pointer command that names no place: it lands wherever the pointer is."""
        if cmd.n is not None or cmd.has_point:
            return False
        return cmd.verb in ("click", "double", "scroll") or (
            cmd.verb in ("hold", "release") and tuple(cmd.keys or ()) == (MOUSE,))

    async def _window_spot(self, ctx: TurnContext) -> tuple | None:
        """Where the window Voxling looked at is now: (handle, rect); (0, ()) when it closed; None when unknown."""
        if ctx.window is None or not ctx.window.hwnd:
            return None
        look = getattr(self.shell, "window_info", None)
        try:
            if look is not None:
                now = await asyncio.to_thread(look, ctx.window.hwnd)
            else:
                now = await asyncio.to_thread(self.shell.foreground)
                if now is None or now.hwnd != ctx.window.hwnd:
                    return None  # another window is in front: this one may be where it was
        except Exception:  # noqa: BLE001
            return None
        return (now.hwnd, tuple(now.rect)) if now is not None else (0, ())

    async def _window_under(self, point: tuple[int, int] | None) -> tuple | None:
        """The window under a screen point (never one of Voxling's own): (handle, rect), or None."""
        look = getattr(self.shell, "window_at", None)
        if point is None or look is None:
            return None
        try:
            now = await asyncio.to_thread(look, int(point[0]), int(point[1]))
        except Exception:  # noqa: BLE001
            return None
        return (now.hwnd, tuple(now.rect)) if now is not None else None

    async def guard(self, cmd: Command, ctx: TurnContext, element: Element | None) -> ActionResult | None:
        """The safety half of ``_run`` for a step that another path carries out itself (the screen worker's
        accessible-control actions): the mode, the copy-only rule, the gate with the context ``_run`` gives
        it, the question, the mode again after the question, and whether ``element`` is still on screen.

        None = go ahead. A judgement that raises refuses the step: it never runs unchecked (fail closed).
        """
        try:
            return await self._guard(cmd, ctx, element)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the safety check for a %s step failed; the step was refused", cmd.verb)
            return _fail("denied", UNCHECKED)

    async def _guard(self, cmd: Command, ctx: TurnContext, element: Element | None) -> ActionResult | None:
        from ..core.commands import describe
        from ..core.plan import target_point

        self._follow_mode(ctx)
        acting = ctx.mode in ("background", "drive")
        if cmd.verb == "type" and element is not None and element.secure:
            from ..core.redact import remember_secret

            remember_secret(cmd.text)
        terminal = acting and self._puts_text(cmd) and await self._focus_terminal(ctx)
        if acting and self._copy_only_refuses(cmd, ctx, element, bool(terminal)):
            return _fail("denied", COPY_ONLY_REFUSAL)
        point = target_point(cmd, ctx.frame, ctx.table)
        lands, target = await self._landing(cmd, point)
        verdict = self.gate.check(
            cmd, mode=ctx.mode, element=element, window=ctx.window, recent_text=ctx.recent_text,
            held=self._held(), point=lands, target=target, terminal=terminal,
            page=await self._calendar_page(ctx) if acting else _page(ctx),
            opens=await self._what_opens(cmd, ctx, element, bool(terminal)) if acting else None,
        )
        if verdict.decision == "deny":
            return _fail("denied", verdict.reason or N_("Voxling does not do that."))
        if getattr(verdict, "waived", False):
            _skipped_question()
        if verdict.decision == "confirm" and ctx.mode != "dry-run" and not self._answered(ctx, verdict, element):
            asked = verdict.ask or self._risk_title(ctx, verdict.risk, describe(cmd, element), element)
            approved = await self._yes({
                "kind": "risk", "risk": verdict.risk, "title": asked, "detail": verdict.reason,
                "secure": bool(element is not None and element.secure),
                "x": point[0] if point else None, "y": point[1] if point else None,
            })
            if not approved:
                return _fail("cancelled", N_("You did not allow this step."))
            _guests_yes(verdict)
            if ctx.consent is not None:
                ctx.consent.give(verdict.risk, f"{asked} {verdict.reason}")
        self._follow_mode(ctx)  # the user may have switched to Practice or "Show me how" while we waited
        if ctx.mode == "guide":
            return _fail("refused", GUIDE_REFUSAL)
        if ctx.mode == "dry-run":
            return _ok("dry-run", PRACTICE_STEP)
        if element is not None and not await self._is_current(element):
            return _fail("stale_element", N_("The screen changed and that element is gone or has moved."))
        return None

    async def _open(self, cmd: Command, ctx: TurnContext, resolved: tuple | None, link: str,
                    looked_up: bool) -> ActionResult:
        if not looked_up and opens_remote(cmd.text):
            # The user said yes to the share; what it holds is judged before it starts.
            resolved, link, looked_up = await self._look_up(cmd.text)
            if resolved is not None:
                again = self.gate.check(cmd, mode=ctx.mode, window=ctx.window, resolved=resolved, link=link)
                if again.decision == "deny":
                    return _fail("denied", again.reason or N_("Voxling does not do that."))
        launch = getattr(self.shell, "open_resolved", None)
        if looked_up and launch is not None:
            result = await asyncio.to_thread(launch, cmd.text, resolved, activate=True)
        else:
            result = await asyncio.to_thread(self.shell.open, cmd.text, activate=True)
        if result.ok:
            ctx.acted = True
        return result

    async def _landing(self, cmd: Command, point: tuple[int, int] | None) -> tuple[tuple[int, int] | None, Any]:
        """(the screen point a pointer command lands on, the window there) for the user's limits
        (``SafetyGate.access``). The pointer's own position for a bare click; (None, None) for keys
        and without limits."""
        access = getattr(self.gate, "access", None)
        if access is None or cmd.verb not in _LANDING_VERBS:
            return None, None
        if cmd.verb in ("hold", "release") and tuple(cmd.keys or ()) != (MOUSE,):
            return None, None
        if point is None:
            try:
                point = await asyncio.to_thread(self.capture.cursor_pos) if self.capture is not None else None
            except Exception:
                point = None
        if point is None:
            return None, None
        window_at = getattr(self.shell, "window_at", None)
        target = None
        if window_at is not None:
            try:
                target = await asyncio.to_thread(window_at, int(point[0]), int(point[1]))
            except Exception:
                target = None
        return (int(point[0]), int(point[1])), target

    async def _drag_end(self, cmd: Command, ctx: TurnContext, verdict: Verdict, lands: tuple[int, int] | None,
                        target: Any) -> Verdict:
        """``verdict`` with the user's limits where a drag ends: the gate judged the window it starts in, and dropping
        a file on an app set to "Ask first" is a step in that app. Also notes the apps this command was judged for."""
        apps = {str(getattr(w, "app", "") or "").casefold() for w in (ctx.window, target)}
        access = getattr(self.gate, "access", None)
        if cmd.verb == "drag" and lands is not None and access is not None and verdict.decision != "deny":
            if ctx.frame is not None and cmd.x2 is not None and cmd.y2 is not None:
                point = tuple(int(v) for v in ctx.frame.to_screen(cmd.x2, cmd.y2))
                window_at = getattr(self.shell, "window_at", None)
                end = None
                if window_at is not None:
                    try:
                        end = await asyncio.to_thread(window_at, *point)
                    except Exception:  # noqa: BLE001 - as in ``_landing``
                        end = None
                limit = access.judge_command("drag", window=ctx.window, point=point, target=end)
                if end is not None:
                    apps.add(str(getattr(end, "app", "") or "").casefold())
                if limit is not None and limit.decision == "deny":
                    return limit
                if limit is not None and ctx.mode != "dry-run" and str(limit.reason) not in str(verdict.reason):
                    reason = join(limit.reason, verdict.reason) if verdict.decision == "confirm" else limit.reason
                    verdict = Verdict("confirm", reason, verdict.risk or limit.risk, ask=verdict.ask)
        ctx.judged_apps = frozenset(apps)
        return verdict

    def _carries_text(self, cmd: Command, ctx: TurnContext, verdict: Verdict) -> Verdict:
        """``verdict``, or a question when ``open`` gets an address that takes along text Voxling read
        (``core.addresses``). What is on the screen now counts as read, for a ``do`` line too."""
        trail = getattr(self.skills, "trail", None)
        if trail is None or ctx.user_directed:
            return verdict
        if ctx.table is not None:
            trail.note_text(ctx.table.to_prompt())
        if cmd.verb != "open" or verdict.decision != "allow" or not cmd.text.strip().lower().startswith(
                ("http:", "https:", "www.")):
            return verdict
        why = self.skills.address_question(cmd.text.strip())
        return Verdict("confirm", why, "privacy") if why else verdict

    async def _what_opens(self, cmd: Command, ctx: TurnContext, element: Element | None,
                          terminal: bool) -> str | None:
        """For the gate: whether a double-click, Enter or "Open" here starts a program, by the files themselves."""
        found = opening(cmd, element, ctx.window, ctx.recent_text, self._held(), terminal)
        look = getattr(self.shell, "what_opens", None)
        if found is None or look is None:
            return None
        try:
            return await asyncio.to_thread(look, ctx.window, found.how, found.texts)
        except Exception:  # noqa: BLE001 - cannot tell: the gate asks
            log.warning("looking up what a step opens failed", exc_info=True)
            return None

    async def _look_up(self, target: str) -> tuple[tuple | None, str, bool]:
        """(what the shell resolves ``target`` to, the program a shortcut starts, whether it was looked up)."""
        resolve = getattr(self.shell, "resolve", None)
        if resolve is None:
            return None, "", False
        try:
            hit = await asyncio.to_thread(resolve, target)
        except Exception:
            log.warning("looking up an open target failed", exc_info=True)
            return None, "", True  # nothing unjudged is launched: the open reports "not found"
        link = ""
        if hit is not None and hit[0] == "shortcut":
            target_of = getattr(self.shell, "shortcut_target", None)
            if target_of is not None:
                try:
                    link = str(await asyncio.to_thread(target_of, hit[1]) or "")
                except Exception:
                    link = ""
        return hit, link, True

    # ------------------------------------------------------------------ background skills

    _SKILL_ERRORS = {
        "invalid": "bad_command", "unknown": "bad_command", "off": "refused", "refused": "refused",
        "denied": "denied", "declined": "cancelled", "timeout": "failed", "failed": "failed",
        "asking": "failed",  # nothing done yet: the model asks the user where to save (core.save_place)
    }

    async def _skill(self, cmd: Command, ctx: TurnContext) -> ActionResult:
        """A ``do`` line: the SkillRunner checks the arguments, the mode and the skill's own risk,
        asks through ``events.confirm`` (the pill) when the skill wants a yes, and runs it."""
        from ..core.commands import skill_call

        name, args = skill_call(cmd)  # CommandError -> bad_command

        async def confirm(request: dict) -> bool:
            approved = bool(await self.events.confirm(request))
            self._follow_mode(ctx)  # the user may have switched to Practice or "Show me how" meanwhile
            return approved and ctx.mode in ("background", "drive")

        out = await self.skills.call(name, args, mode=ctx.mode, confirm=confirm)
        ctx.skill_out = out
        status = out.get("status", "failed")
        if out.get("ok") and status in ("done", "practice"):
            if status == "done":
                ctx.skill_ran = True
            return _ok("skill" if status == "done" else "dry-run", str(out.get("summary") or ""))
        detail = out.get("error") or out.get("summary") or N_("That did not work.")
        if status == "asking":
            detail = str(out.get("summary") or detail)  # what to ask, for the model
        return _fail(self._SKILL_ERRORS.get(status, "failed"), detail)

    # ------------------------------------------------------------------ helpers

    async def _resolve_element(self, cmd: Command, ctx: TurnContext) -> Element | None:
        if cmd.n is not None:
            return ctx.table.get(cmd.n) if ctx.table is not None else None
        if cmd.has_point and ctx.table is not None and cmd.verb in POINTER_VERBS | INK_VERBS:
            return ctx.table.at(int(cmd.x), int(cmd.y))  # type: ignore[arg-type]
        if cmd.verb == "type":
            return await self._focused(ctx)
        return None

    async def _calendar_page(self, ctx: TurnContext) -> list | None:
        """The controls of the window for the gate's rules about a calendar's guests (``core.guest_field``): as this
        turn read them, and read now for a step that came without them (a key press names no control) when the window
        is a calendar's. Any other window is not read for this."""
        page = _page(ctx)
        if page is not None or ctx.frame is None or ctx.window is None or self.elements is None:
            return page
        from ..core import guest_field

        if not guest_field.may_hold(ctx.window):
            return None
        try:
            table = await asyncio.to_thread(self.elements.snapshot, ctx.frame, ctx.window.hwnd)
        except Exception:  # noqa: BLE001 - a window that can't be read is judged by what is known
            return None
        return list(table.elements) if table is not None else None

    async def _focused(self, ctx: TurnContext) -> Element | None:
        """The focused element, when it is inside the target window."""
        if ctx.frame is None or ctx.window is None:
            return None
        fn = getattr(self.elements, "focused_element", None)
        if fn is None:
            return None
        try:
            return await asyncio.to_thread(fn, ctx.frame, ctx.window.hwnd)
        except Exception:
            return None

    async def _focus_terminal(self, ctx: TurnContext) -> bool:
        """Is the focused control in the target window a terminal's input (``elements.focus_terminal``)?"""
        fn = getattr(self.elements, "focus_terminal", None)
        if fn is None or ctx.window is None or not ctx.window.hwnd:
            return False
        try:
            return bool(await asyncio.to_thread(fn, ctx.window.hwnd))
        except Exception:
            return False

    @staticmethod
    def _puts_text(cmd: Command) -> bool:
        """Typing, pasting, or a key that runs or pastes a command line (Enter, Ctrl+V, Shift+Insert)."""
        if cmd.verb == "type":
            return True
        if cmd.verb in ("press", "hold") and tuple(cmd.keys or ()) != (MOUSE,):
            keys = set(cmd.keys or ())
            return "enter" in keys or pastes(keys)
        return False

    def _copy_only_refuses(self, cmd: Command, ctx: TurnContext, seen: Element | None, terminal: bool) -> bool:
        """In a request only to copy ("copy the install command"): no typing or pasting into a terminal, and once
        something was copied, none anywhere; Enter in a terminal neither. Other keys (Enter in a dialog) go on."""
        if not self._puts_text(cmd) or not asks_only_to_copy(ctx.request):
            return False
        here = terminal or in_terminal(ctx.window, seen)
        if cmd.verb == "type" or pastes(cmd.keys or ()):
            return here or ctx.copied
        return here  # Enter: it runs the command line only in a terminal

    @staticmethod
    def _copies(cmd: Command, ctx: TurnContext) -> bool:
        """Did this command copy something: clipboard.set, Ctrl+C or Ctrl+Insert, a "Copy" button?"""
        if cmd.verb == "do":
            out = ctx.skill_out or {}
            return out.get("skill") == "clipboard.set" or str(cmd.text or "").lstrip().startswith("clipboard.set")
        if cmd.verb == "press":
            keys = {base_modifier(k) or k for k in cmd.keys or ()}
            return "ctrl" in keys and bool(keys & {"c", "insert"}) and not keys & {"alt", "win"}
        if cmd.verb in ("click", "double"):
            label = cmd.text or ""
            if not label and cmd.n is not None and ctx.table is not None:
                found = ctx.table.get(cmd.n)
                label = found.name if found is not None else ""
            return label.strip().lower().startswith(("copy", "kopi", "copi", "نسخ"))
        return False

    async def _copies_secret(self, cmd: Command, ctx: TurnContext) -> bool:
        """Does the control this copy comes from, or its window, name a password, a code, a key or a vault?"""
        from ..core.allow_all import copies_secret

        element = ctx.table.get(cmd.n) if cmd.n is not None and ctx.table is not None else None
        if element is None and cmd.verb == "press":
            element = await self._focused(ctx)
        return copies_secret(ctx.window, element, cmd.text or "")

    @staticmethod
    def _address_bar(element: Element | None, ctx: TurnContext) -> bool:
        """Is ``element`` the address bar of a browser window (typing there replaces its text)?"""
        if element is None:
            return False
        from ..win.input import is_address_bar

        app = str(getattr(ctx.window, "app", "") or "") if ctx.window is not None else ""
        return is_address_bar(str(element.role or ""), str(element.name or ""), app)

    @staticmethod
    def _presses_focused(cmd: Command) -> bool:
        """Enter or Space on its own presses the focused control (a button, a link)."""
        return cmd.verb in ("press", "hold") and bool(set(cmd.keys or ()) & {"enter", "space"})

    async def _implicit_element(self, cmd: Command, ctx: TurnContext) -> Element | None:
        """For the gate: the element a command with no target of its own acts on."""
        at_pointer = (cmd.verb in ("click", "double") and cmd.n is None and not cmd.has_point) or (
            cmd.verb in ("hold", "release") and tuple(cmd.keys) == (MOUSE,))
        if at_pointer:
            return await self._element_at_pointer(ctx)
        if self._presses_focused(cmd):
            return await self._focused(ctx)
        return None

    async def _element_at_pointer(self, ctx: TurnContext) -> Element | None:
        if ctx.frame is None or ctx.table is None or self.capture is None:
            return None
        try:
            pos = await asyncio.to_thread(self.capture.cursor_pos)
        except Exception:
            return None
        if not pos:
            return None
        fx, fy = ctx.frame.from_screen(pos[0], pos[1])
        if not ctx.frame.contains_frame_point(fx, fy):
            return None
        return ctx.table.at(fx, fy)

    def _held(self) -> tuple[str, ...]:
        """The keys the input backend is holding down from an earlier ``hold``."""
        held = getattr(self.input, "held", None)
        if held is None:
            return ()
        try:
            keys = held()
        except Exception:
            return ()
        if isinstance(keys, tuple) and len(keys) == 2 and all(isinstance(part, tuple) for part in keys):
            keys = keys[0]  # SendInputBackend.held(): (keys, mouse buttons)
        return tuple(str(k) for k in keys or ())

    async def _is_current(self, element: Element) -> bool:
        if self.elements is None:
            return True
        try:
            return bool(await asyncio.to_thread(self.elements.is_current, element))
        except Exception:
            return False

    def _follow_mode(self, ctx: TurnContext) -> None:
        """A mode the user picks mid-task applies from the next step on, including a step that
        was waiting for approval: Practice (dry-run) rehearses, "Show me how" (guide) never acts."""
        if ctx.mode in ("background", "drive") and self.settings.mode in ("dry-run", "guide"):
            ctx.mode = self.settings.mode

    async def _allow_drive(
        self, cmd: Command, ctx: TurnContext, label: str, point: tuple[int, int] | None, why: str,
        seen: Element | None = None,
    ) -> ActionResult | bool:
        """A Background step needs the real pointer or keyboard. True = go ahead.

        With "ask" a yes covers this one step; with "session" (the default) it covers every
        step until Voxling closes or the user presses Esc twice; "always" never asks.
        """
        if self.monitor is None or not self.monitor.healthy():
            return _fail("no_kill_switch", NO_KILL_SWITCH)  # do not ask for what cannot safely happen
        if ctx.drive_ok:
            return True
        policy = self.settings.drive_fallback
        if policy == "never":
            return _fail("needs_drive", join(why, NEVER_DRIVE) if why else NEVER_DRIVE)
        if policy == "always" and self.settings.drive_allowed:
            ctx.drive_granted = True
            return True
        if policy == "session" and SESSION.mouse_ok:
            ctx.drive_granted = True
            return True
        from ..core.allow_all import active

        if active(self.settings):
            _skipped_question()  # Allow everything: no "may Voxling use your mouse?" question
            ctx.drive_granted = True
            return True
        approved, moved = await self.ask(
            {
                "kind": "drive",
                "title": ctx.drive_label or label,
                "detail": N_("This step needs your real mouse and keyboard. If you allow it, Voxling will not ask "
                             "again until you close it.") if policy == "session"
                else N_("This step needs your real mouse and keyboard for a moment."),
                "x": point[0] if point else None,
                "y": point[1] if point else None,
            }, cmd, ctx, seen, point,
        )
        if not approved:
            return _fail("cancelled", N_("You did not allow Voxling to use the mouse and keyboard."))
        if policy == "session":
            SESSION.mouse_ok = True
        ctx.drive_granted = True
        return True if moved is None else moved

    # ------------------------------------------------------------------ dry run

    async def _dry_run(self, cmd: Command, ctx: TurnContext) -> ActionResult:
        from ..core.plan import plan_events

        if cmd.verb == "open":
            resolve = getattr(self.shell, "resolve", None)
            # A share on another computer is never looked up in Practice: only touching it sends the
            # user's Windows sign-in (NTLM) to that computer.
            if resolve is not None and not opens_remote(cmd.text):
                found = await asyncio.to_thread(resolve, cmd.text)
                if found is None:
                    return _fail("no_target", fmt('Could not find anything called "{name}" to open.', name=cmd.text))
            await asyncio.sleep(0.35)
            return _ok("dry-run", fmt('Would open "{name}".', name=cmd.text))  # tr: a practice run: nothing is opened
        cursor = None
        try:
            cursor = await asyncio.to_thread(self.capture.cursor_pos)
        except Exception:
            cursor = None
        events = plan_events(cmd, ctx.frame, ctx.table, cursor=cursor)  # raises CommandError when impossible
        await asyncio.sleep(0.4)  # long enough to see where the companion landed
        return _ok("dry-run", fmt("{n} mouse and keyboard actions planned, none carried out.", n=len(events)))  # tr: a practice run; {n} is a number, almost always more than one

    # ------------------------------------------------------------------ background (UI Automation)

    async def _background(self, cmd: Command, ctx: TurnContext, element: Element | None) -> ActionResult:
        needs = lambda why: _fail("needs_drive", why)  # noqa: E731
        if self.elements is None:
            return needs(N_("Accessibility is not available."))
        verb = cmd.verb

        if verb in ("click", "double"):
            if cmd.button != "left":
                return needs(N_("A right or middle click needs the mouse."))
            if element is None:
                return needs(N_("Nothing accessible is at that spot."))
            if not element.enabled:
                return _fail("element_disabled", fmt('"{name}" is disabled.', name=element.name or element.role))
            if not await self._is_current(element):
                return _fail("stale_element", N_("The screen changed and that element is gone or has moved."))
            double = verb == "double" or cmd.count >= 2
            action = choose_click_action(element, double=double)
            if action is None:
                return needs(N_("That element cannot be pressed without the mouse."))
            # On a list row a plain Invoke only selects; "open" asks for the double-click meaning.
            how = "open" if double and action == "invoke" else ""
            return await asyncio.to_thread(self.elements.act, element, action, how)

        if verb == "type":
            if element is None:
                return needs(N_("No text field has focus."))
            if "set_value" not in element.actions:
                return needs(N_("That field only accepts typed keys."))
            if "\n" in cmd.text or "\t" in cmd.text:
                return needs(N_("Text with Enter or Tab has to be typed."))
            if not element.enabled:
                return _fail("element_disabled", fmt('"{name}" is disabled.', name=element.name or element.role))
            if not await self._is_current(element):
                return _fail("stale_element", N_("The screen changed and that field is gone or has moved."))
            # Typing into the focused field adds to it, except in a browser's address bar: there it replaces.
            replace_all = cmd.n is not None or ctx.over or self._address_bar(element, ctx)
            text = cmd.text if replace_all else (element.value or "") + cmd.text
            return await asyncio.to_thread(self.elements.act, element, "set_value", text)

        if verb == "focus":
            if element is None or "focus" not in element.actions:
                return needs(N_("That element cannot take focus without a click."))
            return await asyncio.to_thread(self.elements.act, element, "focus", "")

        if verb == "scroll":
            if element is None or "scroll" not in element.actions:
                return needs(N_("Scrolling here needs the mouse wheel."))
            direction = "down" if cmd.dy > 0 else "up" if cmd.dy < 0 else "right" if cmd.dx > 0 else "left"
            notches = max(1, min(20, abs(cmd.dy) or abs(cmd.dx)))
            # "down 3" is three wheel notches; a bare direction would be a whole page.
            return await asyncio.to_thread(self.elements.act, element, "scroll", f"{direction} {notches}")

        return needs(N_("Key presses and pointer moves need the keyboard and mouse."))

    async def _pause_gate(self, ctx: TurnContext) -> ActionResult | None:
        """While the user's touch has Voxling paused (``win.handback``): wait for their "continue" (or answer
        "paused" at once, for the live model). None = go ahead."""
        keeper = keeper_of(self.input)
        if keeper is None or not keeper.paused:
            return None
        if not ctx.wait_on_pause:
            return _fail("paused", PAUSED_WAITING)
        how = await self._wait_ready(keeper, ctx)
        if how == "stopped":
            return _fail("cancelled", N_("Stopped."))
        if how == "abandoned":
            return _fail("cancelled", PAUSE_ABANDONED)
        return None

    async def _wait_ready(self, keeper: Any, ctx: TurnContext) -> str:
        started = time.monotonic()
        try:
            return await keeper.wait_ready(ctx.should_stop)
        finally:
            self.waited += time.monotonic() - started

    async def _cut_short(self, ctx: TurnContext, keeper: Any) -> ActionResult:
        """The user's touch stopped this step part-way. A typed task or a screen job waits for their "continue"
        first, so what comes next is planned from the screen as they left it; the live model hears at once."""
        if ctx.wait_on_pause:
            how = await self._wait_ready(keeper, ctx)
            if how == "stopped":
                return _fail("cancelled", N_("Stopped."))
            if how == "abandoned":
                return _fail("cancelled", PAUSE_ABANDONED)
        return _fail("paused", PAUSED_STEP)

    @staticmethod
    def _uia_first(cmd: Command, element: Element | None) -> bool:
        """Can this "Use my mouse" step be tried through UI Automation first? Only pointer steps on a known
        element (typing and keys never move the pointer, and typed keys are what that mode promises): a left click
        that presses, ticks, selects or opens it, a scroll, a focus. A click into a text field stays a real click:
        where it lands puts the caret."""
        if element is None or cmd.verb not in ("click", "double", "scroll", "focus"):
            return False
        if cmd.verb in ("click", "double"):
            if cmd.button != "left" or set(cmd.keys or ()) - {MOUSE}:
                return False  # a right click, or a click with a modifier held, means something UIA cannot say
            double = cmd.verb == "double" or cmd.count >= 2
            return choose_click_action(element, double=double) in ("invoke", "toggle", "select", "expand")
        return True

    # ------------------------------------------------------------------ drive (SendInput)

    async def _drive(self, cmd: Command, ctx: TurnContext, element: Element | None, *,
                     seen: Element | None = None, verdict: Verdict | None = None) -> ActionResult:
        self._follow_mode(ctx)  # the mouse/keyboard question may have waited on the user
        if ctx.mode == "guide":
            return _fail("refused", GUIDE_REFUSAL)
        if ctx.mode == "dry-run":
            return await self._dry_run(cmd, ctx)
        if self.input is None:
            return _fail("failed", N_("Mouse and keyboard control is not available on this system."))
        if cmd.n is not None and element is not None and not await self._is_current(element):
            return _fail("stale_element", N_("The screen changed and that element is gone or has moved."))

        # No real input without a working kill switch: Esc twice and "your input wins" live in the hooks.
        if self.monitor is None:
            return _fail("no_kill_switch", NO_KILL_SWITCH)
        probe = getattr(self.monitor, "probe", None)
        alive = await asyncio.to_thread(self._probe, probe) if probe is not None else self.monitor.healthy()
        if not alive:
            return _fail("no_kill_switch", NO_KILL_SWITCH)
        for _ in range(24):  # the user may still be letting go of the talk shortcut
            if not self.monitor.held_modifiers():
                break
            await asyncio.sleep(0.05)
        else:
            return _fail("refused", N_("Let go of the keys you are holding, then try again."))

        keeper = keeper_of(self.input)
        if keeper is None:
            return await self._drive_steps(cmd, ctx, element, seen, verdict, None, 0)
        held = await self._pause_gate(ctx)  # the question may have waited while the user's touch paused Voxling
        if held is not None:
            return held
        from ..win.handback import keeps_front

        seq = keeper.begin_step(keep_front=keeps_front(ctx.request))
        try:
            return await self._drive_steps(cmd, ctx, element, seen, verdict, keeper, seq)
        finally:
            keeper.end_step()

    async def _drive_steps(self, cmd: Command, ctx: TurnContext, element: Element | None, seen: Element | None,
                           verdict: Verdict | None, keeper: Any, seq: int) -> ActionResult:
        """The part of ``_drive`` that brings the window forward and posts the input (inside a burst)."""
        from ..core.plan import plan_events

        # The input must land in the window Voxling looked at, never in whatever happens to be in front.
        if ctx.window is not None and ctx.window.hwnd:
            hwnd = ctx.window.hwnd
            if not await asyncio.to_thread(self._is_front, hwnd):
                if ctx.activated:
                    return _fail("not_in_front", FRONT_CHANGED)  # it was in front earlier this turn
                ctx.activated = True
                brought = await asyncio.to_thread(self.shell.activate, hwnd)
                await asyncio.sleep(0.12)
                if not brought or not await asyncio.to_thread(self._is_front, hwnd):
                    return _fail("not_in_front", NOT_IN_FRONT)
                if keeper is not None:
                    keeper.note_front(hwnd)  # Voxling put it in front: it may go back behind the user's window
                # Also when the focus was read before: a question that was open meanwhile (the mouse and keyboard
                # one) took the window from the front, and an app may put the keyboard elsewhere when it comes back.
                if cmd.n is None and not cmd.has_point and (
                        cmd.verb == "type" or self._presses_focused(cmd) or self._puts_text(cmd)):
                    stopped = await self._check_focus_again(cmd, ctx, verdict)
                    if stopped is not None:
                        return stopped
            ctx.activated = True

        if is_paste(cmd) and (ctx.secure_target or any(e is not None and e.secure for e in (element, seen))):
            cmd = replace(cmd, keys=())  # a password is typed, never put on the clipboard
        cursor = await asyncio.to_thread(self.capture.cursor_pos)
        back = ctx.pointer_at if ctx.pointer_at is not None and ctx.pointer_at != cursor else None
        events: list[InputEvent] = plan_events(cmd, ctx.frame, ctx.table, cursor=back or cursor)
        if back is not None:  # the yes was for a click where the pointer was then
            events = [InputEvent("mouse_move", back[0], back[1]), InputEvent("sleep", ms=30), *events]
        if cmd.verb == "type" and self._address_bar(element if element is not None else seen, ctx):
            from ..win.input import select_all_first

            events = select_all_first(events)  # the address replaces the one there, never runs on after it
        covered = await asyncio.to_thread(self._covered, events, ctx.judged_apps)
        if covered is not None:
            return covered
        ctx.posted_input = True
        # Post in small pieces so Esc twice (or the user's own touch) can cut a long drag or a long text short.
        for i in range(0, len(events), 4):
            if ctx.should_stop():
                await asyncio.to_thread(self.input.release_all)
                return _fail("cancelled", N_("Stopped."))
            if keeper is not None and keeper.interrupted(seq):
                ctx.acted = ctx.acted or i > 0
                return await self._cut_short(ctx, keeper)
            await asyncio.to_thread(self.input.post, events[i : i + 4])
        if keeper is not None and keeper.interrupted(seq):
            ctx.acted = True
            return await self._cut_short(ctx, keeper)
        ctx.acted = True
        self._note_text(cmd, ctx, self._held(), ctx.focus_now if ctx.focus_now is not None else seen)
        return _ok("sendinput")

    async def _check_focus_again(self, cmd: Command, ctx: TurnContext, before: Verdict | None) -> ActionResult | None:
        """The target window was only now brought forward, so what has focus in it can be read only
        now (with Voxling's panel in front it was outside the window). A password field or a "Send"
        button that has focus gets the question it would have had. None = go ahead."""
        from ..core.commands import describe

        focused = await self._focused(ctx)
        if focused is None:
            return None
        ctx.focus_now = focused
        if cmd.verb == "type" and focused.secure:
            from ..core.redact import remember_secret

            remember_secret(cmd.text)  # a password: scrubbed from history, logs and errors from now on
            ctx.secure_target = True
        terminal = self._puts_text(cmd) and await self._focus_terminal(ctx)
        if self._copy_only_refuses(cmd, ctx, focused, bool(terminal)):
            return _fail("denied", COPY_ONLY_REFUSAL)
        verdict = self.gate.check(cmd, mode=ctx.mode, element=focused, window=ctx.window,
                                  recent_text=ctx.recent_text, held=self._held(), terminal=terminal,
                                  page=await self._calendar_page(ctx),
                                  opens=await self._what_opens(cmd, ctx, focused, bool(terminal)))
        if verdict.decision == "deny":
            return _fail("denied", verdict.reason or N_("Voxling does not do that."))
        if verdict.decision != "confirm":
            return None
        if before is not None and (before.decision, str(before.reason)) == ("confirm", str(verdict.reason)):
            return None  # the user was asked exactly this already
        approved = await self._yes(
            {"kind": "risk", "risk": verdict.risk, "title": verdict.ask or describe(cmd, focused),
             "detail": verdict.reason, "x": None,
             "y": None,
             "secure": bool(ctx.secure_target or focused.secure)})
        if not approved:
            return _fail("cancelled", N_("You did not allow this step."))
        _guests_yes(verdict)
        self._follow_mode(ctx)
        if ctx.mode == "guide":
            return _fail("refused", GUIDE_REFUSAL)
        if ctx.mode == "dry-run":
            return await self._dry_run(cmd, ctx)
        hwnd = ctx.window.hwnd if ctx.window is not None else 0
        if hwnd and not await asyncio.to_thread(self._is_front, hwnd):
            # The question may have taken the foreground: bring the window back once.
            brought = await asyncio.to_thread(self.shell.activate, hwnd)
            await asyncio.sleep(0.12)
            if not brought or not await asyncio.to_thread(self._is_front, hwnd):
                return _fail("not_in_front", NOT_IN_FRONT)
        return None

    def _covered(self, events: list[InputEvent], judged: frozenset[str] = frozenset()) -> ActionResult | None:
        """The gate judged the target window, but a click lands on whatever is on top at that spot: never one of
        Voxling's own windows (its confirmation pill), one running as administrator, or an app set to "Ask first"
        that came there after the step was judged (``judged``: the apps it was judged for)."""
        window_at = getattr(self.shell, "window_at", None)
        if window_at is None:
            return None
        points = {(e.x, e.y) for e in events
                  if e.kind in ("mouse_down", "mouse_up", "scroll") and e.x is not None and e.y is not None}
        for x, y in points:
            try:
                try:
                    hit = window_at(x, y, include_own=True)
                except TypeError:
                    hit = window_at(x, y)
            except Exception:
                continue
            if hit is None:
                continue
            if getattr(hit, "own", False):
                return _fail("denied", OWN_WINDOW_IN_THE_WAY)
            if getattr(hit, "elevated", False):
                return _fail("elevated_window", ADMIN_WINDOW_IN_THE_WAY)
            access = getattr(self.gate, "access", None)
            if access is not None:
                # A drag ends somewhere else than it starts: the user's limits hold for every point.
                limit = access.judge_command("click", point=(x, y), target=hit)
                if limit is not None and (limit.decision == "deny"
                                          or str(getattr(hit, "app", "") or "").casefold() not in judged):
                    return _fail("denied", limit.reason)
        return None

    @staticmethod
    def _note_text(cmd: Command, ctx: TurnContext, held: tuple[str, ...] = (), seen: Element | None = None) -> None:
        """Keep ``recent_text`` equal to what is typed but not yet submitted.

        The gate asks before an Enter that would send typed text. Once Enter has
        gone through, that text is submitted, so it must not make every later
        Enter in the task ask again. A character pressed as a key is typed text
        too: "rd /s /q c:" with its last letter pressed is still that line, and so is a key held
        down (it types at least once) or pressed with Shift ("shift+;" is ":"). ``held`` are the
        keys still held from an earlier ``hold``.

        In a chat or mail window an Enter submits the typed text only where it lands in a message box
        (``seen``: the control that had the keyboard). One that picked a mention, a search result or a
        recipient leaves the message unsent, so the text is kept and the Enter that sends it is asked about.
        """
        if cmd.verb == "type":
            ctx.recent_text += cmd.text
            if cmd.text.endswith(("\n", "\r")) and not unsent_after_enter(ctx.window, seen, held):
                ctx.recent_text = ""
        elif cmd.verb in ("press", "hold"):
            keys = tuple(k for k in (cmd.keys or ()) if k != MOUSE)
            if not keys:
                return
            if "enter" in keys:
                pressed = {base_modifier(k) or k for k in keys + tuple(held or ())}
                if unsent_after_enter(ctx.window, seen, pressed):
                    if ctx.recent_text and not ctx.recent_text.endswith("\n"):
                        ctx.recent_text += "\n"  # that line is done: the next one is judged by itself
                else:
                    ctx.recent_text = ""
                return
            mods = {base_modifier(k) for k in keys + tuple(held or ())} - {None}
            if mods - {"shift"}:
                return  # a shortcut, not a character
            plain = [k for k in keys if base_modifier(k) is None]
            if len(plain) != 1:
                return
            key = plain[0]
            if key == "backspace":
                ctx.recent_text = ctx.recent_text[:-1]
            else:
                ch = key if len(key) == 1 else " " if key == "space" else ""  # Tab moves the focus: not text
                if ch and "shift" in mods:
                    ch = _SHIFTED.get(ch, ch.upper())  # a US layout: the commonest, and what the rules read
                ctx.recent_text += ch

    def _is_front(self, hwnd: int) -> bool:
        """Is the target window (or its own dialog) the real foreground window right now?"""
        check = getattr(self.shell, "is_foreground", None)
        if check is not None:
            return bool(check(hwnd))
        return _foreground_is(hwnd)

    @staticmethod
    def _probe(probe) -> bool:
        """Prove both hooks are alive: the keyboard hook is what Esc twice relies on."""
        try:
            return bool(probe(keyboard=True))
        except TypeError:
            return bool(probe())

    # ------------------------------------------------------------------ overlay ink

    async def _ink(self, cmd: Command, ctx: TurnContext, element: Element | None) -> ActionResult:
        from ..core.plan import target_point

        verb = cmd.verb
        if verb == "clear":
            self.events.ink_clear()
            return _ok("overlay")
        frame = ctx.frame
        if frame is None:
            return _fail("no_target", N_("There is no screenshot to point at."))
        scale = frame.region[2] / max(1, frame.width)
        if verb == "point":
            pt = target_point(cmd, frame, ctx.table)
            if pt is None:
                return _fail("bad_command", "point needs X Y or #N.")
            label = cmd.text or (element.name if element is not None else "")
            self.events.target(pt[0], pt[1], label)
            await asyncio.sleep(0.7)  # give the user time to follow
            return _ok("overlay")
        if verb == "circle":
            x, y = frame.to_screen(cmd.x or 0, cmd.y or 0)
            self.events.ink("circle", [x, y, max(6, int(cmd.r * scale))], 0)
            return _ok("overlay")
        if verb == "arrow":
            x1, y1 = frame.to_screen(cmd.x or 0, cmd.y or 0)
            x2, y2 = frame.to_screen(cmd.x2 or 0, cmd.y2 or 0)
            self.events.ink("arrow", [x1, y1, x2, y2], 0)
            return _ok("overlay")
        if verb == "highlight":
            if cmd.n is not None and element is not None:
                x, y, w, h = element.screen_rect
            else:
                x, y = frame.to_screen(cmd.x or 0, cmd.y or 0)
                w, h = int(cmd.w * scale), int(cmd.h * scale)
            self.events.ink("highlight", [x, y, max(4, w), max(4, h)], 0)
            return _ok("overlay")
        return _fail("bad_command", f"Unknown overlay command {verb}.")
