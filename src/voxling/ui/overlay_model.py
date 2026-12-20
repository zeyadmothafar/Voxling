"""What the overlay shows, as plain time-driven state. No widgets, no painting.

Everything here is driven by an explicit clock (``now`` in milliseconds) so the
state machine and its timing can be tested without an event loop. Positions
are physical screen px.

Each model's ``advance(now)`` returns when it next needs attention:
``0`` = it is animating, give it the next frame; ``n > 0`` = nothing to draw
until ``n`` ms from now (a slow loop asks for a frame every ``n`` ms);
``None`` = at rest. It sets ``dirty`` when what it draws has changed.

The orb has one visual vocabulary (``LOOKS``) fed by two sources: the live
conversation (``liveState``) and the task (``companionState``).
``resolve_state`` folds them into one name; the orb then morphs to that
state's look over ``theme.DUR_ORB`` on Voxling's one curve.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, fields
from typing import NamedTuple

from ..brain.evidence import CHECKED_LABEL, UNCONFIRMED_LABEL
from . import theme
from .bridge import COMPANION_STATES, LIVE_STATES
from .overlay_geometry import Box, Flight, Point, Tween, clamp, ease_out, ease_out_cubic, lerp

log = logging.getLogger("voxling.overlay")

Wake = float | None
RGB = tuple[float, float, float]

DONE_LINGER_MS = 1500.0  # the green wash of "done", before it fades back
SHAKE_MS = 360.0  # the one short shake on error
SIGN_MS = 300.0  # a painted sign (pause bars, check) drawing in
BREATH_S = 4.0  # the listening breath
PULSE_S = 2.4  # the reconnecting pulse
MIC_ATTACK_MS = 28.0  # level smoothing: quick to rise...
MIC_RELEASE_MS = 220.0  # ...slower to fall
SPK_ATTACK_MS = 35.0
SPK_RELEASE_MS = 180.0
LEVEL_EPS = 0.002  # a level this close to its target has arrived
CAPTION_LINGER_MS = 2500.0  # a finished line stays this long
CAPTION_FADE_MS = float(theme.DUR_SLOW)
INK_DRAW_MS = float(theme.DUR_SLOW)
INK_FADE_MS = float(theme.DUR_SLOW)
INK_MAX_ITEMS = 64
TRANSCRIPT_LINGER_MS = CAPTION_LINGER_MS  # kept for callers of the old name

# Sizes (DIPs).
ORB_D = 56.0  # full size
IDLE_D = 40.0  # the quiet bead
RING_OUT_D = 50.0  # the ring of glass around a target
RING_IN_D = 26.0
FLIGHT_STRETCH = 0.5  # the most a flight stretches the drop (1.5 x as long)
FLIGHT_SPEED_FULL = 2.2  # physical px per ms at which the stretch is full

# Frame intervals (ms) for the slow loops. 0 = every frame.
SLOW_FRAME_MS = 33.0
PULSE_FRAME_MS = 50.0


def soonest(a: Wake, b: Wake) -> Wake:
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def _rgb(hex_color: str) -> RGB:
    h = hex_color.lstrip("#")
    return (float(int(h[0:2], 16)), float(int(h[2:4], 16)), float(int(h[4:6], 16)))


# --------------------------------------------------------------------------- levels


class LevelFollower:
    """A loudness level, smoothed: fast attack, slower release.

    ``push`` takes whatever arrives (it may be NaN, infinite, negative or a
    string) and keeps a sane target in 0..1; ``step`` moves towards it.
    """

    def __init__(self, attack_ms: float = MIC_ATTACK_MS, release_ms: float = MIC_RELEASE_MS) -> None:
        self.attack_ms = attack_ms
        self.release_ms = release_ms
        self.value = 0.0
        self.target = 0.0

    def push(self, level: object) -> bool:
        """Set a new target. False (and no change) for something that is not a level."""
        try:
            v = float(level)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        if math.isnan(v):
            return False
        self.target = clamp(v, 0.0, 1.0)
        return True

    def step(self, dt_ms: float, smooth: bool = True) -> bool:
        """Advance by ``dt_ms``. Returns True when the value changed."""
        old = self.value
        if not smooth:
            self.value = self.target
            return self.value != old
        if dt_ms <= 0.0 or self.value == self.target:
            return False
        tau = self.attack_ms if self.target > self.value else self.release_ms
        k = 1.0 - math.exp(-dt_ms / tau)
        v = self.value + (self.target - self.value) * k
        if abs(v - self.target) < LEVEL_EPS:
            v = self.target
        self.value = clamp(v, 0.0, 1.0)
        return self.value != old

    @property
    def settled(self) -> bool:
        return self.value == self.target

    def reset(self) -> None:
        self.value = self.target = 0.0


# --------------------------------------------------------------------------- looks


@dataclass(frozen=True)
class Look:
    """Everything about how the orb looks in one state. All numbers blend."""

    c0: RGB
    c1: RGB
    c2: RGB
    diameter: float
    energy: float  # brightness of the liquid, 0..1
    spin: float  # how fast the liquid moves: its waves travel (and thinking's swirl turns) this many turns per second
    gather: float  # 0 = liquid lying in the bottom of the drop, 1 = drawn into a turning S swirl
    breath: float  # relative scale of the slow breath
    ripple: float  # rim deformation per unit of mic level (share of the radius)
    swell_mic: float  # growth per unit of mic level
    swell_spk: float  # growth per unit of speaker level
    glow_spk: float  # inner light per unit of speaker level
    pulse: float  # slow brightness pulse
    bloom: float  # faint coloured light around the drop
    # Still cues: each live state has one, painted the same with motion on or
    # off, so a single frame (or a user with animations turned off) can tell
    # them apart without colour and without movement. 0 = absent, 1 = full.
    arc: float = 0.0  # a bright arc on a third of the rim (connecting, reconnecting); turns with ``spin``
    band: float = 0.0  # a thin bright ring just inside the rim (listening, hearing); grey with a struck microphone while muted
    band_wave: float = 0.0  # that ring drawn as a wave (hearing); its lobes travel with ``wave``
    motes: float = 0.0  # three points of light circling the gathered core (thinking)
    core: float = 0.0  # a hot core of light at the centre, even in silence (speaking)
    hollow: float = 0.0  # a clear hole at the centre: the ring it becomes on a target (acting); a light runs round it
    slosh: float = 1.0  # how high the liquid's surface waves: 0 = lying flat and still (paused)
    arc_gap: float = 0.0  # the arc broken in the middle (reconnecting: the line is down), so it differs from connecting by shape

    def blend(self, other: "Look", t: float) -> "Look":
        if t <= 0.0:
            return self
        if t >= 1.0:
            return other
        values = {}
        for f in fields(self):
            a, b = getattr(self, f.name), getattr(other, f.name)
            if isinstance(a, tuple):
                values[f.name] = tuple(lerp(x, y, t) for x, y in zip(a, b))
            else:
                values[f.name] = lerp(a, b, t)
        return Look(**values)  # type: ignore[arg-type]


def _look(colors: tuple[str, str, str], diameter: float, energy: float, **kw: float) -> Look:
    base = dict(spin=0.0, gather=0.0, breath=0.0, ripple=0.0, swell_mic=0.0, swell_spk=0.0, glow_spk=0.0, pulse=0.0, bloom=0.0)
    base.update(kw)
    return Look(_rgb(colors[0]), _rgb(colors[1]), _rgb(colors[2]), diameter, energy, **base)  # type: ignore[arg-type]


# The orb's states, by what the user should see. Each differs by a painted
# shape that holds in a still frame, not only by colour or motion:
# Inside every drop is the same molten orange liquid (theme.ORB_COLORS); how it
# moves, and the mark on top of it, say what Voxling is doing:
#   idle          a small, dim bead, the liquid still, no mark
#   connecting    a bright arc on a third of the rim (it turns while motion is on)
#   listening     a thin bright ring just inside the rim (it breathes), the liquid gently rocking;
#                 muted: a quiet grey ring round a struck-through microphone, and the liquid dimmed
#   hearing       that ring as a wave; the rim ripples, and the liquid surges, with the voice
#   thinking      the liquid drawn into a turning S swirl round a gold core, three points of light circling
#   speaking      a hot white core of light (it rises and falls with the voice)
#   acting        a hole at the centre, the ring it becomes on a target, a light running round it
#   reconnecting  the connecting arc broken in the middle, in amber (with a slow pulse)
#   error / paused / done   "!", bars, a check; red, amber (the liquid lying flat), green

VISUAL_STATES: tuple[str, ...] = (
    "idle", "connecting", "listening", "hearing", "thinking", "speaking", "acting", "reconnecting", "error", "paused", "done",
)
LOOKS: dict[str, Look] = {
    "idle": _look(theme.ORB_COLORS["off"], IDLE_D, 0.26, slosh=0.7),
    "connecting": _look(theme.ORB_COLORS["connecting"], ORB_D, 0.80, spin=0.75, bloom=0.05, arc=1.0),
    "listening": _look(theme.ORB_COLORS["listening"], ORB_D, 0.80, spin=0.08, breath=0.025, bloom=0.05, band=1.0),
    "hearing": _look(
        theme.ORB_COLORS["hearing"], ORB_D, 0.84, spin=0.24, ripple=0.08, swell_mic=0.12, bloom=0.08, band=1.0, band_wave=1.0,
        slosh=1.15,
    ),
    "thinking": _look(theme.ORB_COLORS["thinking"], ORB_D, 0.86, spin=0.28, gather=1.0, bloom=0.06, motes=1.0),
    "speaking": _look(
        theme.ORB_COLORS["speaking"], ORB_D, 0.74, spin=0.10, swell_spk=0.06, glow_spk=0.95, bloom=0.08, core=1.0,
    ),
    "acting": _look(theme.ORB_COLORS["acting"], 46.0, 0.86, spin=0.16, bloom=0.05, hollow=1.0),
    "reconnecting": _look(theme.ORB_COLORS["reconnecting"], 50.0, 0.62, spin=0.12, pulse=0.24, arc=1.0, slosh=0.6, arc_gap=1.0),
    "error": _look(theme.ORB_COLORS["error"], 50.0, 0.86, slosh=0.45),
    "paused": _look(theme.ORB_COLORS["paused"], 52.0, 0.84, slosh=0.0),
    "done": _look(theme.ORB_COLORS["done"], ORB_D, 0.92, spin=0.05, bloom=0.06, slosh=0.6),
}

# The states with a painted sign inside the drop.
SIGNS: dict[str, str] = {"paused": "pause", "error": "error", "done": "check"}

# States whose label is worth reading beside the orb (the rest speak by shape).
LABELLED_STATES = ("error", "paused", "reconnecting")
# The completion contract (brain.evidence): a finished job says whether it was checked. "Done ✓ (checked)"
# is read beside the green check; "Finished, not confirmed" shows in amber with "!", never the check.
DONE_CHECKED = CHECKED_LABEL
NOT_CONFIRMED = UNCONFIRMED_LABEL


def resolve_state(live: str, task: str) -> str:
    """Fold the live conversation's state and the task's state into what the orb shows.

    What needs the user wins (waiting for them, something wrong), then what
    Voxling is doing aloud, then what it is doing on screen.
    """
    if task == "paused":
        return "paused"
    if live == "error" or task == "error":
        return "error"
    if live == "reconnecting":
        return "reconnecting"
    if task == "done":
        return "done"
    if live in ("connecting", "hearing", "speaking", "thinking", "acting"):
        return live
    if task == "working":
        return "acting"
    if task == "listening":  # hold-to-talk: the microphone is open
        return "hearing"
    if task == "thinking":
        return "thinking"
    if live == "listening":
        return "listening"
    return "idle"


def frame_interval(state: str) -> Wake:
    """How often a state's own motion needs a frame: 0 = every frame, None = never."""
    if state in ("connecting", "hearing", "speaking"):
        return 0.0
    if state in ("listening", "thinking", "acting", "done"):
        return SLOW_FRAME_MS
    if state == "reconnecting":
        return PULSE_FRAME_MS
    return None


class OrbFrame(NamedTuple):
    """One frame of the orb, everything the painter needs."""

    x: float  # physical px
    y: float
    radius: float  # DIPs, swell and breath included
    stretch: float  # 1 = round; >1 a capsule along ``angle``
    angle: float  # radians, direction of travel
    ripple: float  # rim deformation, share of the radius
    wave: float  # seconds: the clock of the ripple's lobes
    ring: float  # 0 = a drop, 1 = a ring around the target
    c0: RGB
    c1: RGB
    c2: RGB
    energy: float
    light: float  # inner light, 0..1 (speaking, and the level when motion is off)
    spin: float  # radians
    gather: float
    bloom: float
    shake: float  # DIPs sideways
    opacity: float
    sign: str  # "", "pause", "error", "check"
    sign_t: float  # how much of the sign is drawn
    # The still cues (see Look); they blend between states like everything else.
    arc: float = 0.0
    band: float = 0.0
    band_wave: float = 0.0
    motes: float = 0.0
    core: float = 0.0
    hollow: float = 0.0
    muted: float = 0.0  # the microphone is muted in the conversation, 0..1 (eases in and out)
    slosh: float = 1.0  # the liquid's waves (see Look)
    arc_gap: float = 0.0  # the arc's break (see Look)


# --------------------------------------------------------------------------- the orb


class OrbModel:
    """The orb: what it is doing, where it is and how it is moving."""

    def __init__(self) -> None:
        self.live = "off"
        self.task = "idle"
        self.live_label = ""
        self.task_label = ""
        self.state = "idle"  # resolved, see resolve_state
        self.enabled = True  # settings.companion_enabled
        self.animate = True  # Windows' "show animations"
        self.x = 0.0
        self.y = 0.0
        self.placed = False
        self.home: Point | None = None  # where it rests (physical)
        self.pin: Point | None = None  # the target it sits on
        self.target_label = ""
        self.flight: Flight | None = None
        self.homing = False
        self.presence = Tween(0.0)
        self.attach = Tween(1.0)  # the action label's opacity (0 in flight)
        self.ring = Tween(0.0)
        self.muted = False  # the user muted the microphone in the conversation (bridge.liveMuted)
        self.camera = False  # the conversation sees the webcam (bridge.liveCamera): a badge shows by the orb
        self.private = False  # a private conversation is on (bridge.privateChanged): a shield shows by the orb
        self.allow_all = False  # Allow everything is on (bridge.allowAllChanged): a lightning bolt shows by the orb
        self.mute = Tween(0.0)  # how much of the muted look shows
        self.state_t0 = 0.0
        self.task_t0 = 0.0
        self.mic = LevelFollower(MIC_ATTACK_MS, MIC_RELEASE_MS)
        self.spk = LevelFollower(SPK_ATTACK_MS, SPK_RELEASE_MS)
        self.spin = 0.0
        self.wave = 0.0
        self.shake_t0: float | None = None
        self.vel: Point = (0.0, 0.0)
        self.angle = 0.0
        self.dirty = False
        self.keep_inside: Box | None = None
        self._from = LOOKS["idle"]
        self._to = LOOKS["idle"]
        self._mix_t0 = -1e12
        self._last: float | None = None
        self._quantum = (-1, -1)  # quantised levels, when animation is off

    # ----- the look ---------------------------------------------------------

    def look(self, now: float) -> Look:
        if not self.animate:
            return self._to
        t = (now - self._mix_t0) / theme.DUR_ORB
        if t >= 1.0:
            return self._to
        return self._from.blend(self._to, ease_out(t))

    def morphing(self, now: float) -> bool:
        return self.animate and now - self._mix_t0 < theme.DUR_ORB

    def visible(self, now: float) -> bool:
        return self.placed and self.presence.value(now) > 0.004

    @property
    def in_flight(self) -> bool:
        return self.flight is not None

    def label_text(self) -> str:
        """The label beside the orb: the target while acting, else a state that needs words."""
        if self.pin is not None and self.target_label:
            return self.target_label
        if self.state in LABELLED_STATES:
            return self.task_label if self.task in ("paused", "error") and self.task_label else (self.live_label or self.task_label)
        if self.state == "done" and self.task == "done" and self.task_label == DONE_CHECKED:
            return self.task_label
        return ""

    # ----- events -----------------------------------------------------------

    def set_live(self, state: str, label: str, now: float) -> bool:
        if state not in LIVE_STATES:
            log.warning("unknown live state %r", state)
            return False
        self.live, self.live_label = state, label or ""
        if state == "off":
            self.mic.reset()
            self.spk.reset()
            self.set_muted(False, now)  # a new conversation starts unmuted
            self.camera = False  # no conversation, no camera frames
        self.dirty = True
        self._resolve(now)
        return True

    def set_private(self, on: bool) -> bool:
        """Private mode turned on or off. True when that changed anything."""
        on = bool(on)
        if on == self.private:
            return False
        self.private = on
        self.dirty = True
        return True

    def set_allow_all(self, on: bool) -> bool:
        """Allow everything turned on or off. True when that changed anything."""
        on = bool(on)
        if on == self.allow_all:
            return False
        self.allow_all = on
        self.dirty = True
        return True

    def set_camera(self, on: bool) -> bool:
        """The conversation's camera turned on or off. True when that changed anything."""
        on = bool(on) and self.live != "off"
        if on == self.camera:
            return False
        self.camera = on
        self.dirty = True
        return True

    def set_muted(self, muted: bool, now: float) -> bool:
        """The microphone was muted (True) or unmuted in the conversation. Only
        shows while a conversation is on."""
        muted = bool(muted)
        if muted == self.muted:
            return False
        self.muted = muted
        self.mute.to(1.0 if muted else 0.0, now, theme.DUR_STATE if self.animate else 0.0)
        self.dirty = True
        return True

    def set_task(self, state: str, label: str, now: float) -> bool:
        if state not in COMPANION_STATES:
            log.warning("unknown companion state %r", state)
            return False
        if state != self.task:
            self.task_t0 = now
        self.task, self.task_label = state, label or ""
        if state == "idle":
            self._drop_target(now)
        self.dirty = True
        self._resolve(now)
        return True

    def set_home(self, point: Point | None, now: float) -> None:
        if point == self.home:
            return
        self.home = point
        self.dirty = True

    def set_target(self, x: float, y: float, label: str, now: float) -> None:
        """Fly to a physical point (or jump when hidden or animations are off)."""
        start = self.position(now)
        self.pin = (float(x), float(y))
        self.target_label = label or ""
        self.homing = False
        self.dirty = True
        shown = self.placed and self.presence.target > 0.0
        if not (shown and self.animate):
            self._land(now)
            return
        flight = Flight.plan(start, self.pin, now, theme.DUR_FLIGHT, self.keep_inside)
        if flight.dur <= 0.0:
            self._land(now)
            return
        self.flight = flight
        self.ring.to(0.0, now, theme.DUR_FAST)
        self.attach.set(0.0)  # the new label belongs to the landing, never to where it leaves from

    def release(self, now: float) -> None:
        """Leave the target and go home."""
        if self.pin is None and not (self.flight is not None and not self.homing):
            return
        if self.flight is not None:
            self.x, self.y = self.flight.pos(now)
            self.flight = None
        self.pin = None
        self.target_label = ""
        self.ring.to(0.0, now, theme.DUR_ORB if self.animate else 0.0)
        self.dirty = True

    def set_mic(self, level: object) -> bool:
        return self.mic.push(level)

    def set_levels(self, mic: object, speaker: object) -> bool:
        a = self.mic.push(mic)
        b = self.spk.push(speaker)
        return a or b

    def position(self, now: float) -> Point:
        if self.flight is not None:
            return self.flight.pos(now)
        return (self.x, self.y)

    # ----- internals ----------------------------------------------------------

    def _effective_task(self, now: float) -> str:
        if self.task == "done" and now - self.task_t0 >= DONE_LINGER_MS:
            return "idle"
        return self.task

    def _resolve(self, now: float) -> None:
        state = resolve_state(self.live, self._effective_task(now))
        if state == self.state:
            return
        self._from = self.look(now)
        self._to = LOOKS[state]
        self._mix_t0 = now
        previous, self.state = self.state, state
        self.state_t0 = now
        self.shake_t0 = now if (state == "error" and previous != "error" and self.animate) else None
        self.dirty = True

    def _drop_target(self, now: float) -> None:
        self.pin = None
        self.target_label = ""
        if self.flight is not None and not self.homing:
            self.x, self.y = self.flight.pos(now)
            self.flight = None
        self.ring.to(0.0, now, theme.DUR_ORB if self.animate else 0.0)
        self.attach.set(1.0)

    def _land(self, now: float) -> None:
        if self.pin is not None:
            self.x, self.y = self.pin
        elif self.flight is not None:
            self.x, self.y = self.flight.x1, self.flight.y1
        self.placed = True
        self.flight = None
        self.homing = False
        self.vel = (0.0, 0.0)
        if self.pin is not None:
            self.ring.to(1.0, now, theme.DUR_ORB if self.animate else 0.0)
        self.attach.to(1.0, now, theme.DUR if self.animate else 0.0)
        self.dirty = True

    # ----- time -------------------------------------------------------------

    def advance(self, now: float) -> Wake:
        dt = clamp(now - self._last, 0.0, 250.0) if self._last is not None else 0.0
        self._last = now
        self._resolve(now)  # "done" turning back into what is underneath
        wake: Wake = None

        # Appear and disappear.
        want = 1.0 if (self.enabled and (self.home is not None or self.pin is not None)) else 0.0
        if self.presence.target != want:
            self.presence.to(want, now, (theme.DUR_ORB if want else theme.DUR_SLOW) if self.animate else 0.0)
            self.dirty = True
        if self.task == "done" and now - self.task_t0 < DONE_LINGER_MS:
            wake = soonest(wake, max(1.0, self.task_t0 + DONE_LINGER_MS - now))

        # Move.
        if self.flight is not None:
            if self.homing and self.home is not None and (self.flight.x1, self.flight.y1) != self.home:
                self.flight.retarget(*self.home)
            px, py = self.x, self.y
            self.x, self.y = self.flight.pos(now)
            if dt > 0.0:
                self.vel = ((self.x - px) / dt, (self.y - py) / dt)
                if abs(self.vel[0]) + abs(self.vel[1]) > 0.05:
                    self.angle = math.atan2(self.vel[1], self.vel[0])
            if self.flight.done(now):
                self._land(now)
            self.dirty = True
            wake = 0.0
        elif self.pin is not None:
            if (self.x, self.y) != self.pin or not self.placed:
                self.x, self.y = self.pin
                self.placed = True
                self.dirty = True
        elif self.home is not None and self.enabled:
            hx, hy = self.home
            gap = math.hypot(hx - self.x, hy - self.y)
            if not self.placed or not self.animate or self.presence.value(now) < 0.05:
                if (self.x, self.y) != (hx, hy) or not self.placed:
                    self.x, self.y = hx, hy
                    self.placed = True
                    self.dirty = True
            elif gap > 0.5:
                self.homing = True
                self.flight = Flight.plan((self.x, self.y), (hx, hy), now, theme.DUR_FLIGHT, self.keep_inside)
                self.attach.to(0.0, now, theme.DUR_FAST)
                self.dirty = True
                wake = 0.0
        if self.flight is None and self.vel != (0.0, 0.0):
            self.vel = (0.0, 0.0)
            self.dirty = True

        look = self.look(now)
        # The liquid moves and the ripple's lobes travel only while motion is on.
        if self.animate and dt > 0.0:
            self.spin = (self.spin + look.spin * dt / 1000.0 * 2.0 * math.pi) % (2.0 * math.pi * 1000.0)
            self.wave += dt / 1000.0
        mic_changed = self.mic.step(dt, self.animate)
        spk_changed = self.spk.step(dt, self.animate)
        if self.animate:
            if (look.ripple > 0.0 or look.swell_mic > 0.0) and (mic_changed or not self.mic.settled):
                self.dirty = True
                wake = 0.0
            if (look.swell_spk > 0.0 or look.glow_spk > 0.0) and (spk_changed or not self.spk.settled):
                self.dirty = True
                wake = 0.0
        else:
            # Without motion the level is a simple brightness, repainted only when it visibly changes.
            q = (round(self.mic.value * 16) if look.ripple > 0.0 else -1, round(self.spk.value * 16) if look.glow_spk > 0.0 else -1)
            if q != self._quantum:
                self._quantum = q
                self.dirty = True

        shown = self.presence.value(now) > 0.0 or want > 0.0
        if self.animate and shown:
            loop = frame_interval(self.state)
            if loop is not None:
                self.dirty = True
                wake = soonest(wake, loop)

        # One-shot effects.
        if (self.presence.active(now) or self.attach.active(now) or self.ring.active(now) or self.morphing(now)
                or self.mute.active(now)):
            self.dirty = True
            wake = 0.0
        if self.shake_t0 is not None:
            if now - self.shake_t0 < SHAKE_MS:
                self.dirty = True
                wake = 0.0
            else:
                self.shake_t0 = None
                self.dirty = True
        if self.animate and self.state in ("paused", "error", "done") and now - self.state_t0 < SIGN_MS:
            self.dirty = True
            wake = 0.0
        return wake

    def frame(self, now: float) -> OrbFrame:
        look = self.look(now)
        presence = self.presence.value(now)
        r = look.diameter / 2.0 * (0.55 + 0.45 * presence)
        energy = look.energy
        ripple = 0.0
        t = now / 1000.0
        # Speaking lights the inside with the speaker level; with motion off the
        # microphone's level is shown the same way, as brightness, instead of a ripple.
        light = look.glow_spk * self.spk.value
        if self.animate:
            if look.breath > 0.0:
                r *= 1.0 + look.breath * math.sin(2.0 * math.pi * (now - self.state_t0) / 1000.0 / BREATH_S)
            r *= 1.0 + look.swell_mic * self.mic.value + look.swell_spk * self.spk.value
            ripple = look.ripple * self.mic.value
            energy += 1.5 * look.ripple * self.mic.value
            if look.pulse > 0.0:
                s = math.sin(2.0 * math.pi * t / PULSE_S)
                energy += look.pulse * s
                r *= 1.0 + 0.02 * s
        else:
            light += (0.8 if look.ripple > 0.0 else 0.0) * self.mic.value
        stretch = 1.0
        if self.flight is not None and self.animate:
            speed = math.hypot(*self.vel)
            stretch = 1.0 + FLIGHT_STRETCH * clamp(speed / FLIGHT_SPEED_FULL, 0.0, 1.0)
        sign = SIGNS.get(self.state, "")
        if self.state == "paused" and self.task == "paused" and self.task_label == NOT_CONFIRMED:
            sign = "error"  # "!": look at what was done, nothing is waiting
        sign_t = 1.0 if not self.animate else ease_out_cubic((now - self.state_t0) / SIGN_MS)
        x, y = self.position(now)
        muted = self.mute.value(now) if self.live != "off" else 0.0
        return OrbFrame(
            x, y, r, stretch, self.angle, ripple, self.wave, self.ring.value(now),
            look.c0, look.c1, look.c2, clamp(energy, 0.0, 1.2), clamp(light, 0.0, 1.0), self.spin, look.gather, look.bloom,
            self.shake_dx(now), presence, sign, sign_t,
            look.arc, look.band, look.band_wave, look.motes, look.core, look.hollow, muted, look.slosh, look.arc_gap,
        )

    def shake_dx(self, now: float) -> float:
        if self.shake_t0 is None:
            return 0.0
        t = (now - self.shake_t0) / SHAKE_MS
        if not 0.0 <= t < 1.0:
            return 0.0
        return 5.0 * math.sin(t * math.pi * 6.0) * (1.0 - t) ** 1.5


# Old name, for anything that imported it.
CompanionModel = OrbModel


def still_frame(state: str, x: float = 0.0, y: float = 0.0, radius: float | None = None) -> OrbFrame:
    """The orb in ``state`` at rest, as a still: no motion, no voice, fully shown.

    This is exactly what a user with animations turned off sees once the state
    has settled (at the state's own size unless ``radius`` is given, in DIPs).
    ``x``, ``y`` are where it is, in the coordinates the painter is given.
    Unknown states paint as idle.
    """
    look = LOOKS.get(state, LOOKS["idle"])
    sign = SIGNS.get(state, "")
    r = look.diameter / 2.0 if radius is None else float(radius)
    return OrbFrame(
        float(x), float(y), r, 1.0, 0.0, 0.0, 0.0, 0.0, look.c0, look.c1, look.c2, clamp(look.energy, 0.0, 1.2), 0.0, 0.0,
        look.gather, look.bloom, 0.0, 1.0, sign, 1.0,
        look.arc, look.band, look.band_wave, look.motes, look.core, look.hollow, 0.0, look.slosh, look.arc_gap,
    )


# --------------------------------------------------------------------------- captions


class CaptionLine:
    __slots__ = ("who", "text", "final", "expire", "fade", "serial")

    def __init__(self, who: str) -> None:
        self.who = who
        self.text = ""
        self.final = False
        self.expire: float | None = None
        self.fade = Tween(0.0)
        self.serial = 0

    def opacity(self, now: float) -> float:
        return self.fade.value(now) if self.text else 0.0


CAPTION_SPEAKERS = ("voxling", "you")


class CaptionModel:
    """What is being said: Voxling's line and the user's, each growing word by word.

    ``text`` is always the whole line so far. A final line lingers, then fades.
    """

    def __init__(self) -> None:
        self.lines = {who: CaptionLine(who) for who in CAPTION_SPEAKERS}
        self.animate = True
        self.dirty = False

    def line(self, who: str) -> CaptionLine:
        return self.lines[who]

    def update(self, who: str, text: str, final: bool, now: float) -> bool:
        who = "you" if who == "you" else "voxling" if who == "voxling" else ""
        if not who:
            return False
        line = self.lines[who]
        text = " ".join(str(text or "").split())
        if not text:
            if final:
                self._fade(line, now)
            return True
        if text != line.text:
            line.text = text
            line.serial += 1
        line.final = bool(final)
        line.expire = now + CAPTION_LINGER_MS if final else None
        if line.fade.target != 1.0:
            line.fade.to(1.0, now, theme.DUR_STATE if self.animate else 0.0)
        self.dirty = True
        return True

    def clear(self, now: float) -> None:
        for line in self.lines.values():
            self._fade(line, now)

    def _fade(self, line: CaptionLine, now: float) -> None:
        line.expire = None
        if line.fade.target != 0.0:
            line.fade.to(0.0, now, CAPTION_FADE_MS if self.animate else 0.0)
            self.dirty = True

    def advance(self, now: float) -> Wake:
        wake: Wake = None
        for line in self.lines.values():
            if line.expire is not None and now >= line.expire:
                self._fade(line, now)
            if line.fade.active(now):
                self.dirty = True
                wake = 0.0
            elif line.text and line.fade.target == 0.0:
                line.text = ""
                line.serial += 1
                self.dirty = True
            elif line.expire is not None:
                wake = soonest(wake, max(1.0, line.expire - now))
        return wake


# --------------------------------------------------------------------------- the say card


class BubbleModel:
    """The ``say`` card: something the user must read (a code, an address)."""

    def __init__(self) -> None:
        self.text = ""
        self.ttl = 0.0
        self.expire: float | None = None
        self.fade = Tween(0.0)
        self.animate = True
        self.dirty = False
        self.serial = 0

    @property
    def active(self) -> bool:
        return bool(self.text) and self.fade.target > 0.0

    def opacity(self, now: float) -> float:
        return self.fade.value(now) if self.text else 0.0

    def say(self, text: str, ttl_ms: float, now: float) -> None:
        text = (text or "").strip()
        if not text:
            self.clear(now)
            return
        if text != self.text:
            self.text = text
            self.serial += 1
        self.ttl = max(0.0, float(ttl_ms or 0))
        self.expire = now + self.ttl if self.ttl > 0 else None
        if self.fade.target != 1.0:
            self.fade.to(1.0, now, theme.DUR_PANE if self.animate else 0.0)
        self.dirty = True

    def clear(self, now: float) -> None:
        self.expire = None
        if self.fade.target != 0.0:
            self.fade.to(0.0, now, theme.DUR_SLOW if self.animate else 0.0)
            self.dirty = True

    def on_idle(self, now: float) -> None:
        """Going idle clears a card with no lifetime of its own."""
        if self.active and self.expire is None:
            self.clear(now)

    def advance(self, now: float) -> Wake:
        if self.expire is not None and now >= self.expire:
            self.clear(now)
        if self.fade.active(now):
            self.dirty = True
            return 0.0
        if self.text and self.fade.target == 0.0:
            self.text = ""
            self.serial += 1
            self.dirty = True
            return None
        if self.active and self.expire is not None:
            return max(1.0, self.expire - now)
        return None


# --------------------------------------------------------------------------- ink

INK_SHAPES = ("circle", "arrow", "highlight")


@dataclass
class InkItem:
    id: int
    shape: str
    params: tuple[float, ...]  # physical px
    t0: float
    expire: float | None  # when the fade starts (None = until cleared)
    fade_t0: float | None = None
    animate: bool = True

    def progress(self, now: float) -> float:
        """How much of the shape is drawn, 0..1."""
        if not self.animate:
            return 1.0
        return ease_out_cubic((now - self.t0) / INK_DRAW_MS)

    def alpha(self, now: float) -> float:
        if self.fade_t0 is None:
            return 1.0
        if not self.animate:
            return 0.0
        return clamp(1.0 - (now - self.fade_t0) / INK_FADE_MS, 0.0, 1.0)

    def gone(self, now: float) -> bool:
        return self.fade_t0 is not None and self.alpha(now) <= 0.0

    def animating(self, now: float) -> bool:
        return self.animate and (now - self.t0 < INK_DRAW_MS or self.fade_t0 is not None)

    def bbox(self) -> Box:
        """The shape's bounding box in physical px (no stroke allowance)."""
        p = self.params
        if self.shape == "circle":
            return (p[0] - p[2], p[1] - p[2], 2 * p[2], 2 * p[2])
        if self.shape == "arrow":
            x0, x1 = min(p[0], p[2]), max(p[0], p[2])
            y0, y1 = min(p[1], p[3]), max(p[1], p[3])
            return (x0, y0, x1 - x0, y1 - y0)
        return (p[0], p[1], p[2], p[3])


def parse_ink(shape: str, params: object) -> tuple[float, ...] | None:
    """Validate ink parameters. None means "do not draw this"."""
    if shape not in INK_SHAPES or not isinstance(params, (list, tuple)):
        return None
    try:
        v = tuple(float(p) for p in params)
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(p) for p in v):
        return None
    if shape == "circle":
        if len(v) != 3 or v[2] <= 0:
            return None
        return v
    if len(v) != 4:
        return None
    if shape == "highlight":
        x, y, w, h = v
        if w < 0:
            x, w = x + w, -w
        if h < 0:
            y, h = y + h, -h
        if w == 0 or h == 0:
            return None
        return (x, y, w, h)
    return v


class InkModel:
    """Hints drawn on the screen: circles, arrows, highlights."""

    def __init__(self) -> None:
        self.items: list[InkItem] = []
        self.animate = True
        self.changed: list[InkItem] = []  # items to repaint (drawn, fading or just removed)
        self._next_id = 1

    def draw(self, shape: str, params: object, ttl_ms: float, now: float) -> InkItem | None:
        v = parse_ink(shape, params)
        if v is None:
            log.warning("ignored ink %r with bad parameters", shape)
            return None
        try:
            ttl = max(0.0, float(ttl_ms or 0))
        except (TypeError, ValueError):
            ttl = 0.0
        item = InkItem(self._next_id, shape, v, now, now + ttl if ttl > 0 else None, animate=self.animate)
        self._next_id += 1
        self.items.append(item)
        if len(self.items) > INK_MAX_ITEMS:
            self.changed.extend(self.items[:-INK_MAX_ITEMS])
            del self.items[:-INK_MAX_ITEMS]
        self.changed.append(item)
        return item

    def clear(self, now: float) -> None:
        for item in self.items:
            if item.fade_t0 is None:
                item.fade_t0 = now
                self.changed.append(item)

    def advance(self, now: float) -> Wake:
        wake: Wake = None
        keep: list[InkItem] = []
        for item in self.items:
            if item.fade_t0 is None and item.expire is not None and now >= item.expire:
                item.fade_t0 = now
            if item.gone(now):
                self.changed.append(item)
                continue
            keep.append(item)
            if item.animating(now):
                self.changed.append(item)
                wake = 0.0
            elif item.expire is not None and item.fade_t0 is None:
                wake = soonest(wake, max(1.0, item.expire - now))
        self.items = keep
        return wake
