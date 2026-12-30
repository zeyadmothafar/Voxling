"""The on-screen overlay: Voxling's glass orb, its captions, the action label,
the say card, the drawn hints and the confirmation pill.

Voxling is a drop of living glass resting on the desktop. At rest it is a small
quiet bead at the bottom centre of the display the user works on; in a
conversation it wakes, listens, ripples with the user's voice, gathers its
light while it thinks, pulses while it speaks, and stretches and flies to
whatever it is about to act on.

One transparent, click-through window per display paints everything except
the pill, which takes clicks and is therefore its own small window. During a
conversation a small glass button beside the resting orb mutes the
microphone; the overlay paints it and a small invisible window over it
(``overlay_hit``) takes its clicks, as one does for the resting orb and for
each small badge on its rim (Allow everything, private, camera: pointing at
one says what it means, clicking it changes it). All state
lives in physical screen px (what the Bridge speaks); each window converts to
its own display's device-independent pixels when it paints, and asks to
repaint only the rectangles around what changed.

A single timer drives every animation. It runs at frame rate (never faster
than the display) only while something moves, at a slower rate for slow
loops, sleeps until the next deadline while something merely waits, and is
stopped at rest: the resting bead costs no timer and no repaints. What is
behind each glass element is captured by ``overlay_backdrop`` (one worker for
all of them, a small region each, a few times a second at rest) and the
element repaints only when that changed.

Pieces: ``overlay_geometry`` (coordinates, flight, placement: pure maths),
``overlay_model`` (time-driven state), ``overlay_paint`` (how it looks),
``overlay_glass`` (the material in any shape), ``overlay_backdrop`` (what is
behind), ``overlay_pill`` (the confirmation window), ``overlay_win32`` (ctypes).
"""
from __future__ import annotations

import logging
import math
import time
import warnings
from typing import Callable, NamedTuple, Sequence

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QPainter, QPaintEvent, QScreen
from PySide6.QtWidgets import QWidget

from ..core import guest_card
from . import glass, i18n, theme
from . import overlay_win32 as win32
from .bridge import AppContext
from .i18n import tr
from .overlay_backdrop import CaptureHub, Source
from .overlay_geometry import (
    HOME_GAP,
    Box,
    Monitor,
    Point,
    QtScreenInfo,
    ScreenMap,
    Tween,
    boxes_overlap,
    build_monitors,
    clamp_box,
    grow,
    home_point,
    inset,
    place_box,
    place_pill,
)
from .overlay_glass import Placed, covers
from .overlay_model import (
    ORB_D,
    BubbleModel,
    CaptionModel,
    InkModel,
    OrbFrame,
    OrbModel,
    Wake,
    soonest,
)
from .overlay_paint import (
    CAPTION_GAP,
    CAPTION_MAX_W,
    CAPTION_PAD_X,
    CAPTION_PAD_Y,
    CAPTION_RADIUS,
    GLASS_PAD,
    LABEL_GAP,
    LABEL_MAX_W,
    LABEL_PAD_X,
    LABEL_PAD_Y,
    MUTE_D,
    MUTE_GAP,
    SAY_MAX_LINES,
    SAY_MAX_W,
    SAY_PAD,
    SAY_WELL_PAD,
    YOU_MAX_W,
    YOU_PAD_X,
    YOU_PAD_Y,
    TextBlock,
    camera_badge_box,
    caption_font,
    caption_size,
    ink_bounds,
    label_font,
    label_size,
    layout_tail,
    layout_text,
    orb_bounds,
    orb_glass_box,
    orb_outer_radius,
    private_badge_box,
    allow_all_badge_box,
    paint_allow_all_badge,
    paint_camera_badge,
    paint_ink,
    paint_private_badge,
    paint_mute_button,
    paint_orb,
    paint_say,
    paint_text_glass,
    say_font,
    say_size,
    snap_box,
    text_colors,
    you_font,
)
from .overlay_pill import MARGIN as PILL_MARGIN
from .overlay_spoken import SpokenBlock, SpokenCaption, fading_box, paint_spoken, spoken_size
from .overlay_pill import ConfirmPill

log = logging.getLogger("voxling.overlay")

FRAME_MS = 17  # ~60 fps at most while something moves (and never faster than the display)
IDLE_BUBBLE_MS = 6000.0  # a say card with no lifetime shown while idle still goes away
ENVIRONMENT_RECHECK_MS = 2000.0  # how often "show animations" and the system theme are re-read
SCREEN_SETTLE_MS = 80  # displays change in bursts: rebuild once
CLARITY_MS = 180.0  # frosted <-> clear when the material arrives or no longer covers
WIDTH_MS = float(theme.DUR_STATE)  # a caption growing with its words
CAPTION_RISE = 8.0  # how far a caption rises as it flows out of the orb (DIPs)
PILL_ABOVE_HOME = HOME_GAP + ORB_D + 16.0  # a pill with no target sits above the resting orb
# The mute button's centre, from the resting orb's centre: clear of the orb at its widest
# (hearing at full voice: swell and ripple) by MUTE_GAP.
MUTE_OFFSET = ORB_D / 2.0 * 1.21 + MUTE_GAP + MUTE_D / 2.0
MUTE_SHADOW_PAD = 14.0  # room around the button for its small shadow

# How often each element's backdrop may be captured (ms).
CAPTURE_IDLE_MS = 400.0  # the resting orb: 2.5 a second, and only repainted when it changed
CAPTURE_ORB_MS = 66.0  # the orb while live: 15 a second
CAPTURE_TEXT_MS = 100.0  # captions, the label and the pill: 10 a second
CAPTURE_SAY_MS = 200.0


class _Text(NamedTuple):
    name: str  # "label", "you", "voxling", "say"
    key: int  # Monitor.key of the display it is on
    box: Box  # local DIPs: the glass, as it is drawn this frame
    block: TextBlock | SpokenBlock
    opacity: float
    rise: float


class _OverlayWindow(QWidget):
    """A transparent, click-through, never-focused window covering one display."""

    def __init__(self, owner: "Overlay", key: int):
        super().__init__(None)
        self._owner = owner
        self.key = key
        self.setWindowFlags(
            Qt.WindowType.Tool  # no taskbar button, not in Alt+Tab
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.retranslate()

    def retranslate(self) -> None:
        self.setWindowTitle(tr("Voxling overlay"))  # tr: Name of the invisible, click-through window that shows Voxling's orb and captions.

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt name)
        p = QPainter(self)
        self._owner.paint_display(p, self.key, event.rect())
        p.end()


def _qbox(box: Box) -> QRect:
    return QRectF(*box).toAlignedRect().adjusted(-1, -1, 1, 1)


class Overlay(QObject):
    """Shows what Voxling is doing. Driven entirely by ``ctx.bridge`` signals.

    The keyword arguments exist for tests and the review stills: a clock in
    milliseconds, a pointer source in physical px (which display the user is
    on, when Windows cannot say), a fixed set of displays (which also means
    "create no real windows"), a forced animation switch, and a stand-in for
    the screen behind the glass.
    """

    _foreground = Signal()

    def __init__(
        self,
        ctx: AppContext,
        *,
        clock: Callable[[], float] | None = None,
        pointer: Callable[[], Point | None] | None = None,
        monitors: Sequence[Monitor] | None = None,
        animations: bool | None = None,
        capture_source: Source | None = None,
    ):
        super().__init__()
        self._ctx = ctx
        self._clock = clock or (lambda: time.perf_counter() * 1000.0)
        self._pointer_fn = pointer or self._system_pointer
        self._headless = monitors is not None
        self._animations_override = animations
        self.orb = OrbModel()
        self.orb.allow_all = getattr(getattr(ctx, "settings", None), "allow_all", "off") in ("session", "always")
        self.captions = CaptionModel()
        self.spoken = SpokenCaption()  # Voxling's words as the voice says them; ``captions`` has them while it can't tell
        self.say = BubbleModel()
        self.ink = InkModel()
        self.capture = CaptureHub(self, source=capture_source, threaded=capture_source is None)
        self.capture.changed.connect(self._on_material)
        self._capture_source = capture_source
        self._screens = ScreenMap(monitors or ())
        self._windows: dict[int, _OverlayWindow] = {}
        self._qscreens: dict[int, QScreen] = {}
        self._watched: list[QScreen] = []
        self._windows_hidden = True  # every overlay window is hidden from capture
        self._pill: ConfirmPill | None = None
        self._guest_card = None  # ui.guest_card.GuestCard, made for the first question about an event's guests
        self._hit = None  # the orb's click spot (OrbHitSpot), real windows only
        self.cost = ""  # the conversation's cost so far, the orb's quiet detail ("" when none)
        self._hit_rect: tuple[int, int, int, int] | None = None
        self._mute = None  # the mute button's click spot (MuteSpot): made when it first shows, real windows only
        self._mute_rect: tuple[int, int, int, int] | None = None
        self._mute_place: tuple[int, Box] | None = None  # (display key, local DIPs) while it shows or fades
        self._camera_place: tuple[int, Box] | None = None  # the camera badge (display key, local DIPs) while on
        self._private_place: tuple[int, Box] | None = None  # the private badge (display key, local DIPs) while on
        self._allow_all_place: tuple[int, Box] | None = None  # the Allow everything badge, while it is on
        self._badges: dict = {}  # kind -> the badge's click spot (BadgeSpot), made when it first shows, real windows only
        self._badge_rects: dict[str, tuple] = {}  # kind -> (physical rect, the orb spot's rect) it was last put at
        self._badge_menu = None  # the small menu a click on the private or camera badge opens
        self._mute_fade = Tween(0.0)
        self._mute_hover = Tween(0.0)
        self._mute_press = False
        self._pill_hidden = False
        self._pill_request: dict | None = None
        self._pill_place: tuple[Monitor, Box] | None = None
        self._pill_targeted = False
        self._pal = theme.palette(ctx.settings.theme)
        self._frame: OrbFrame | None = None
        self._orb_mon: Monitor | None = None
        self._texts: dict[str, _Text] = {}
        self._sizes: dict[str, tuple[Tween, Tween]] = {}  # name -> (width, height) of a growing caption
        self._clarity: dict[str, Tween] = {}
        self._mat_version: dict[str, int] = {}
        self._rects: dict[int, dict[str, tuple[Box, object]]] = {}
        self._blocks: dict[tuple, TextBlock] = {}
        self._now = self._clock()
        self._env_checked = -math.inf
        self._animate = True
        self._frame_ms = FRAME_MS
        self._started = False
        self._watcher: win32.ForegroundWatcher | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self.tick)
        self._rebuild_timer = QTimer(self)
        self._rebuild_timer.setSingleShot(True)
        self._rebuild_timer.setInterval(SCREEN_SETTLE_MS)
        self._rebuild_timer.timeout.connect(self._rebuild_screens)
        self._foreground.connect(self._on_foreground, Qt.ConnectionType.QueuedConnection)
        self.frames = 0  # frames stepped since start (for measuring)
        self.dirty_log: dict[int, list[Box]] = {}  # the rectangles the last step asked to repaint, per display
        self.paint_count = 0
        self.paint_ms = 0.0

    # ------------------------------------------------------------------ life

    def start(self) -> None:
        """Create the per-display windows and start listening to the bridge."""
        if self._started:
            return
        self._started = True
        self.orb.enabled = bool(self._ctx.settings.companion_enabled)
        self._pal = theme.palette(self._ctx.settings.theme)
        self._refresh_environment(force=True)
        self._rebuild_screens()
        app = QGuiApplication.instance()
        if app is not None and not self._headless:
            app.screenAdded.connect(self._screens_changed)
            app.screenRemoved.connect(self._screens_changed)
            app.primaryScreenChanged.connect(self._screens_changed)
            self._watcher = win32.ForegroundWatcher(lambda _hwnd: self._foreground.emit())
            if self._native():
                self._watcher.start()
        for signal, slot in self._connections():
            signal.connect(slot)
        if not self._headless:
            self._make_hit_spot()
        self._update_capture()
        self._update_home()
        self.tick()

    def _make_hit_spot(self) -> None:
        """A click on the resting orb starts or ends a conversation; a right click opens the panel."""
        try:
            from .overlay_hit import OrbHitSpot

            hit = OrbHitSpot()
            b = self._ctx.bridge
            hit.clicked.connect(b.liveToggleRequested.emit)
            hit.menu.connect(b.showPanelRequested.emit)
            hwnd = int(hit.winId())
            if self._native():
                win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
            self._register(hit, hwnd)
            if self._native():
                glass.hidden_from_capture(hit)
            self._hit = hit
        except Exception:
            log.exception("the orb's click spot could not be created")
            self._hit = None

    def _at_home(self, f) -> bool:
        """The orb is shown, resting at home (not flying, not ringing a target)."""
        home = self.orb.home
        return (
            f is not None and home is not None and self.home_monitor() is not None and self.orb.enabled
            and abs(f.x - home[0]) < 3 and abs(f.y - home[1]) < 3 and f.ring < 0.05
        )

    def _sync_hit_spot(self, f) -> None:
        """Keep the click spot over the orb while it rests at home; hide it otherwise."""
        hit = self._hit
        if hit is None:
            return
        home = self.orb.home
        mon = self.home_monitor()
        at_home = self._at_home(f)
        if not at_home:
            if hit.isVisible():
                hit.hide()
                self._hit_rect = None
            return
        size = round(hit.width() * mon.dpr)
        want = (int(round(home[0] - size / 2)), int(round(home[1] - size / 2)), size, size)
        if want == self._hit_rect and hit.isVisible():
            return
        self._hit_rect = want
        qscreen = self._qscreens.get(mon.key)
        handle = hit.windowHandle()
        if qscreen is not None and handle is not None and handle.screen() is not qscreen:
            handle.setScreen(qscreen)
        lx, ly = mon.to_local(want[0], want[1])
        hit.move(int(mon.qt_x + lx), int(mon.qt_y + ly))
        if not hit.isVisible():
            hit.show()
        if self._native():
            hwnd = int(hit.winId())
            win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
            win32.set_window_rect(hwnd, *want)
            win32.raise_topmost(hwnd)

    def _make_mute_spot(self) -> None:
        """The click spot over the mute button, made the first time the button shows."""
        try:
            from .overlay_hit import MuteSpot

            spot = MuteSpot()
            spot.clicked.connect(self._mute_clicked)
            spot.hovered.connect(self._mute_hovered)
            spot.pressed.connect(self._mute_pressed)
            spot.set_muted(self.orb.muted)
            hwnd = int(spot.winId())
            if self._native():
                win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
            self._register(spot, hwnd)
            if self._native():
                glass.hidden_from_capture(spot)
            self._mute = spot
        except Exception:
            log.exception("the mute button's click spot could not be created")
            self._mute = None

    def _sync_mute_spot(self, want: bool) -> None:
        """Keep the mute button's click spot over it while it shows; hide it otherwise."""
        if self._headless:
            return
        place = self._mute_place
        mon = self._monitor(place[0]) if place is not None else None
        if not want or mon is None:
            if self._mute is not None and self._mute.isVisible():
                self._mute.hide()
                self._mute_rect = None
            return
        if self._mute is None:
            self._make_mute_spot()
        spot = self._mute
        if spot is None:
            return
        x, y, w, h = place[1]  # type: ignore[index]
        px, py = mon.to_physical(x + w / 2.0, y + h / 2.0)
        size = round(spot.width() * mon.dpr)
        want_rect = (int(round(px - size / 2)), int(round(py - size / 2)), size, size)
        if want_rect == self._mute_rect and spot.isVisible():
            return
        self._mute_rect = want_rect
        qscreen = self._qscreens.get(mon.key)
        handle = spot.windowHandle()
        if qscreen is not None and handle is not None and handle.screen() is not qscreen:
            handle.setScreen(qscreen)
        lx, ly = mon.to_local(want_rect[0], want_rect[1])
        spot.move(int(mon.qt_x + lx), int(mon.qt_y + ly))
        if not spot.isVisible():
            spot.show()
        if self._native():
            hwnd = int(spot.winId())
            win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
            win32.set_window_rect(hwnd, *want_rect)
            win32.raise_topmost(hwnd)

    def _connections(self):
        b = self._ctx.bridge
        return (
            (b.companionState, self._on_state),
            (b.liveState, self._on_live),
            (b.liveUsage, self._on_usage),
            (b.liveMuted, self._on_muted),
            (b.liveCamera, self._on_camera),
            (b.privateChanged, self._on_private),
            (b.allowAllChanged, self._on_allow_all),
            (b.voiceLevel, self._on_voice),
            (b.caption, self._on_caption),
            (b.voiceCaption, self._on_voice_caption),
            (b.pointerTarget, self._on_target),
            (b.pointerRelease, self._on_release),
            (b.inkDraw, self._on_ink_draw),
            (b.inkClear, self._on_ink_clear),
            (b.bubble, self._on_bubble),
            (b.micLevel, self._on_mic),
            (b.transcript, self._on_transcript),
            (b.confirmRequested, self._on_confirm_requested),
            (b.confirmResolved, self._on_confirm_resolved),
            (b.settingsChanged, self._on_settings_changed),
            (i18n.languageChanged, self._on_language),
        )

    def stop(self) -> None:
        """Close everything. Safe to call twice."""
        if not self._started:
            return
        self._started = False
        self._timer.stop()
        self._rebuild_timer.stop()
        for signal, slot in self._connections():
            self._disconnect(signal, slot)
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None
        app = QGuiApplication.instance()
        if app is not None and not self._headless:
            for signal in (app.screenAdded, app.screenRemoved, app.primaryScreenChanged):
                self._disconnect(signal, self._screens_changed)
        self._unwatch_screens()
        self.capture.close()
        for w in self._windows.values():
            w.hide()
            w.close()
            w.deleteLater()
        self._windows.clear()
        self._rects.clear()
        if self._pill is not None:
            self._pill.hide()
            self._pill.close()
            self._pill.deleteLater()
            self._pill = None
        if self._guest_card is not None:
            self._guest_card.hide()
            self._guest_card.close()  # a question still open on it is answered no
            self._guest_card.deleteLater()
            self._guest_card = None
        if self._hit is not None:
            self._hit.hide()
            self._hit.close()
            self._hit.deleteLater()
            self._hit = None
            self._hit_rect = None
        if self._mute is not None:
            self._mute.hide()
            self._mute.close()
            self._mute.deleteLater()
            self._mute = None
            self._mute_rect = None
        for spot in self._badges.values():
            spot.hide()
            spot.close()
            spot.deleteLater()
        self._badges.clear()
        self._badge_rects.clear()
        if self._badge_menu is not None:
            self._badge_menu.close()
            self._badge_menu.deleteLater()
            self._badge_menu = None
        self._mute_place = None
        self._pill_request = None
        self._pill_place = None

    @staticmethod
    def _disconnect(signal, slot) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # PySide warns when nothing was connected
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass  # already gone

    # ------------------------------------------------------------------ introspection

    @property
    def timer_active(self) -> bool:
        """True while the frame timer is running (never at rest)."""
        return self._timer.isActive()

    @property
    def screens(self) -> ScreenMap:
        return self._screens

    @property
    def animations(self) -> bool:
        return self._animate

    @property
    def companion(self) -> OrbModel:  # the old name
        return self.orb

    @property
    def dark(self) -> bool:
        return self._pal.name == "dark"

    def windows(self) -> list[QWidget]:
        """The per-display overlay windows (empty in headless use)."""
        return list(self._windows.values())

    @property
    def pill(self) -> ConfirmPill | None:
        return self._pill

    def pill_placement(self) -> tuple[Monitor, Box] | None:
        """Where the pill is: (display, box in that display's local DIPs)."""
        return self._pill_place if (self._pill is not None and self._pill.active) else None

    def _placement(self, name: str) -> tuple[int, Box] | None:
        t = self._texts.get(name)
        return (t.key, t.box) if t is not None else None

    def label_placement(self) -> tuple[int, Box] | None:
        return self._placement("label")

    def caption_placement(self, who: str) -> tuple[int, Box] | None:
        return self._placement(who)

    def say_placement(self) -> tuple[int, Box] | None:
        return self._placement("say")

    def caption_block(self, who: str) -> TextBlock | None:
        t = self._texts.get(who)
        return t.block if t is not None else None

    chip_placement = label_placement  # old names
    bubble_placement = say_placement

    def orb_frame(self) -> OrbFrame | None:
        return self._frame

    def mute_shown(self) -> bool:
        """True while the mute button beside the orb is shown (or arriving)."""
        return self._mute_place is not None and self._mute_fade.target > 0.0

    def mute_placement(self) -> tuple[int, Box] | None:
        """Where the mute button is while it shows: (display key, box in its local DIPs)."""
        return self._mute_place if self.mute_shown() else None

    @property
    def mute_spot(self):
        """The mute button's click window (MuteSpot), once made; None in headless use."""
        return self._mute

    @property
    def muted(self) -> bool:
        return self.orb.muted

    def home_monitor(self) -> Monitor | None:
        home = self.orb.home
        return self._screens.monitor_at(*home) if home is not None else None

    def glass_elements(self) -> list[str]:
        """The glass elements showing right now (each has a capture region)."""
        names = []
        if self._frame is not None and self.orb.visible(self._now):
            names.append("orb")
        names.extend(self._texts)
        if self._pill is not None and self._pill.active:
            names.append("pill")
        return names

    # ------------------------------------------------------------------ displays

    def _read_qt_screens(self) -> tuple[list[QtScreenInfo], list[QScreen]]:
        infos: list[QtScreenInfo] = []
        screens = list(QGuiApplication.screens())
        primary = QGuiApplication.primaryScreen()
        for s in screens:
            g, a = s.geometry(), s.availableGeometry()
            handle = 0
            try:
                native = s.nativeInterface()
                handle = int(native.handle()) if native is not None else 0
            except Exception:  # not the Windows platform plugin
                handle = 0
            infos.append(
                QtScreenInfo(
                    s.name(), g.x(), g.y(), g.width(), g.height(), float(s.devicePixelRatio()),
                    (float(a.x()), float(a.y()), float(a.width()), float(a.height())), s is primary, handle,
                )
            )
        return infos, screens

    def _screens_changed(self, *_args) -> None:
        if self._started:
            self._rebuild_timer.start()

    def _unwatch_screens(self) -> None:
        for s in self._watched:
            for name in ("geometryChanged", "availableGeometryChanged", "logicalDotsPerInchChanged", "physicalDotsPerInchChanged"):
                try:
                    self._disconnect(getattr(s, name), self._screens_changed)
                except RuntimeError:
                    pass  # the screen itself is already gone
        self._watched = []

    def _rebuild_screens(self) -> None:
        """Re-read the displays and make the windows match them."""
        if self._headless:
            self._after_screens_changed()
            return
        infos, qscreens = self._read_qt_screens()
        monitors = build_monitors(win32.enum_monitors(), infos)
        self._screens = ScreenMap(monitors)
        self._qscreens = {m.key: qscreens[m.key] for m in monitors}
        self._unwatch_screens()
        for s in qscreens:
            if any(s is seen for seen in self._watched):
                continue
            s.geometryChanged.connect(self._screens_changed)
            s.availableGeometryChanged.connect(self._screens_changed)
            s.logicalDotsPerInchChanged.connect(self._screens_changed)
            s.physicalDotsPerInchChanged.connect(self._screens_changed)
            self._watched.append(s)

        # One window per display; windows of displays that went away are closed.
        for key in [k for k in self._windows if k not in self._qscreens]:
            w = self._windows.pop(key)
            w.hide()
            w.close()
            w.deleteLater()
            self._rects.pop(key, None)
        for m in monitors:
            w = self._windows.get(m.key)
            created = w is None
            if w is None:
                w = _OverlayWindow(self, m.key)
                self._windows[m.key] = w
            self._fit_window(w, m, created)
        rates = [s.refreshRate() for s in qscreens if s.refreshRate() > 1.0]
        self._frame_ms = max(FRAME_MS, int(math.ceil(1000.0 / min(rates)))) if rates else FRAME_MS
        self._after_screens_changed()

    def _fit_window(self, w: _OverlayWindow, m: Monitor, created: bool) -> None:
        qscreen = self._qscreens[m.key]
        w.setScreen(qscreen)
        w.setGeometry(qscreen.geometry())
        hwnd = int(w.winId())  # creates the native window without showing it
        handle = w.windowHandle()
        if handle is not None and handle.screen() is not qscreen:
            handle.setScreen(qscreen)
            w.setGeometry(qscreen.geometry())
        if self._native():
            style = win32.ensure_ex_style(hwnd, win32.OVERLAY_EX_STYLE)
            if (style & win32.OVERLAY_EX_STYLE) != win32.OVERLAY_EX_STYLE:
                log.warning("overlay window is missing extended styles: 0x%08X", style)
            rect = win32.window_rect(hwnd)
            want = (m.x, m.y, m.x + m.w, m.y + m.h)
            if rect is not None and rect != want:
                # Qt's mixed-DPI layout put it somewhere else: place it natively.
                win32.set_window_rect(hwnd, m.x, m.y, m.w, m.h)
        if created:
            self._register(w, hwnd)

    def _register(self, window: QWidget, hwnd: int) -> None:
        """Tell the app a window is ours; and to forget it once it is destroyed
        (where the app can): Windows reuses handles, and a stale one would make
        Voxling ignore a later window of the user's."""
        try:
            self._ctx.register_window(hwnd)
        except Exception:
            log.exception("register_window failed")
            return
        forget = getattr(self._ctx, "unregister_window", None)
        if callable(forget):
            def _forget(*_args, h=hwnd, f=forget) -> None:
                try:
                    f(h)
                except Exception:  # noqa: BLE001 - a window going must not raise
                    log.debug("unregister_window failed", exc_info=True)

            window.destroyed.connect(_forget)

    @staticmethod
    def _native() -> bool:
        """True when the windows are real Win32 windows (not the offscreen platform)."""
        return win32.is_windows() and QGuiApplication.platformName() == "windows"

    def _after_screens_changed(self) -> None:
        mons = self._screens.monitors
        if mons:
            x0 = min(m.x for m in mons)
            y0 = min(m.y for m in mons)
            x1 = max(m.x + m.w for m in mons)
            y1 = max(m.y + m.h for m in mons)
            self.orb.keep_inside = (float(x0), float(y0), float(x1 - x0), float(y1 - y0))
        else:
            self.orb.keep_inside = None
        self._blocks.clear()
        self._rects.clear()
        for w in self._windows.values():
            w.update()
        if self._started:
            self._update_capture()
            self._update_home()
        if self._pill is not None and self._pill.active:
            self._place_pill()
        if self._started:
            self.tick()

    def _monitor(self, key: int) -> Monitor | None:
        return next((m for m in self._screens.monitors if m.key == key), None)

    def _system_pointer(self) -> Point | None:
        pos = win32.cursor_pos() if self._native() else None
        if pos is not None:
            return (float(pos[0]), float(pos[1]))
        q = QCursor.pos()
        for m in self._screens.monitors:
            if m.qt_x <= q.x() < m.qt_x + m.lw and m.qt_y <= q.y() < m.qt_y + m.lh:
                return m.to_physical(q.x() - m.qt_x, q.y() - m.qt_y)
        m = self._screens.primary
        return m.to_physical(m.lw / 2.0, m.lh / 2.0) if m is not None else None

    # ------------------------------------------------------------------ the display the user works on

    def _active_monitor(self) -> Monitor | None:
        """The display with the window in front (on Windows), else the one with the pointer."""
        if not self._screens:
            return None
        if self._native() and not self._headless:
            rect = win32.monitor_rect_of_window(win32.foreground_window())
            if rect is not None:
                cx, cy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
                m = next((m for m in self._screens.monitors if m.contains(cx, cy)), None)
                if m is not None:
                    return m
        pointer = self._pointer_fn()
        if pointer is not None:
            return self._screens.monitor_at(*pointer)
        return self._screens.primary

    def _update_home(self) -> None:
        m = self._active_monitor()
        self.orb.set_home(home_point(m) if m is not None else None, self._clock())

    def _on_foreground(self) -> None:
        if not self._started:
            return
        before = self.orb.home
        self._update_home()
        if self.orb.home != before:
            if self._pill is not None and self._pill.active and not self._pill_targeted:
                self._place_pill()
            self._wake()

    # ------------------------------------------------------------------ environment

    def _refresh_environment(self, force: bool = False) -> None:
        """Re-read the animation preference (and a system theme)."""
        now = self._clock()
        if not force and now - self._env_checked < ENVIRONMENT_RECHECK_MS:
            return
        self._env_checked = now
        animate = self._animations_override
        if animate is None:
            pref = getattr(self._ctx.settings, "motion", "system")
            animate = True if pref == "on" else False if pref == "off" else win32.client_animations_enabled()
        self._animate = bool(animate)
        self.orb.animate = self.captions.animate = self.say.animate = self.ink.animate = self._animate
        self.spoken.animate = self._animate
        if self._pill is not None:
            self._pill.animate = self._animate
        if self._ctx.settings.theme not in ("light", "dark"):
            self._set_palette(theme.palette(self._ctx.settings.theme))

    def _set_palette(self, pal: theme.Palette) -> None:
        if pal == self._pal:
            return
        self._pal = pal
        self.orb.dirty = True
        if self._pill is not None:
            self._pill.set_palette(pal)
        for w in self._windows.values():
            w.update()

    def _update_capture(self) -> None:
        """Live glass when it is wanted and possible; frosted otherwise."""
        want = bool(getattr(self._ctx.settings, "glass", True))
        if self._capture_source is not None:
            self.capture.set_enabled(want)
            return
        if not self._native() or self._headless or not self._windows:
            self.capture.set_enabled(False)
            return
        # Every window, not up to the first that fails: the setting ("Let screenshots
        # show Voxling") must reach each of them.
        modes = [glass.capture_mode(w) for w in self._windows.values()]
        spots = (getattr(self, "_hit", None), getattr(self, "_mute", None), getattr(self, "_pill", None),
                 *getattr(self, "_badges", {}).values())
        for spot in spots:
            if spot is not None:
                glass.capture_mode(spot)
        self._windows_hidden = all(m == "live" for m in modes)
        possible = all(m != "frosted" for m in modes)
        # Live under the orb when every window is hidden from capture; otherwise only the screen
        # around each element is captured, so the user's screenshots keep the orb.
        self.capture.set_ambient(not self._windows_hidden)
        self.capture.set_enabled(want and possible)

    # ------------------------------------------------------------------ bridge slots

    def _on_state(self, state: str, label: str) -> None:
        self._refresh_environment()
        now = self._clock()
        previous = self.orb.task
        if not self.orb.set_task(str(state), str(label or ""), now):
            return
        if state == "idle" and previous != "idle":
            self.say.on_idle(now)
        if previous == "listening" and state != "listening":
            you = self.captions.line("you")
            if you.text and not you.final:  # hold-to-talk ended without a final transcript: settle it
                self.captions.update("you", you.text, True, now)
        self._update_home()
        self._wake()

    def _on_usage(self, usage: dict) -> None:
        """The conversation's cost so far, as the orb's quiet detail (its tooltip and screen-reader words)."""
        from .shell_live import cost_words

        self.cost = cost_words(usage) if self.orb.live not in ("off", "error") else ""
        if self._hit is not None:
            self._hit.set_cost(self.cost)

    def _on_live(self, state: str, label: str) -> None:
        if str(state) in ("off", "error"):
            self.cost = ""
            if self._hit is not None:
                self._hit.set_cost("")
        if str(state) == "connecting":
            self.spoken.reset(self._clock())  # the new conversation says how its captions come
        elif str(state) in ("off", "error"):
            self.spoken.settle(self._clock())
        self._refresh_environment()
        if not self.orb.set_live(str(state), str(label or ""), self._clock()):
            return
        if self._mute is not None:
            self._mute.set_muted(self.orb.muted)  # the conversation ended: unmuted again
        self._update_home()
        self._wake()

    def _on_muted(self, muted: bool) -> None:
        """The controller says the microphone is muted (True) or listening again."""
        self.orb.set_muted(bool(muted), self._clock())
        if self._mute is not None:
            self._mute.set_muted(self.orb.muted)
        self._wake()

    def _on_camera(self, on: bool) -> None:
        """The controller says the conversation sees the webcam (True) or the screen again."""
        if self.orb.set_camera(bool(on)):
            self._wake()

    def _on_private(self, on: bool, _local: bool = False) -> None:
        """The controller says a private conversation is on (or not): a shield rides on the orb."""
        if self.orb.set_private(bool(on)):
            self._wake()

    def _on_allow_all(self, value: str) -> None:
        """Allow everything is on (for this session or always) or off: a lightning bolt rides on the orb."""
        if self.orb.set_allow_all(value in ("session", "always")):
            self._wake()

    def allow_all_shown(self) -> bool:
        """The Allow everything badge is by the orb."""
        return self._allow_all_place is not None

    def private_shown(self) -> bool:
        """The private badge is by the orb."""
        return self._private_place is not None

    def camera_shown(self) -> bool:
        """The camera badge is by the orb."""
        return self._camera_place is not None

    def badge_spot(self, kind: str):
        """The click spot over a badge ("allow_all", "private" or "camera"), once made; None in headless use."""
        return self._badges.get(kind)

    def badge_placement(self, kind: str) -> tuple[int, Box] | None:
        """Where a badge is painted (display key, local DIPs), or None while it is off."""
        return {"allow_all": self._allow_all_place, "private": self._private_place,
                "camera": self._camera_place}.get(kind)

    def _make_badge_spot(self, kind: str):
        """The click spot over one badge, made the first time it shows at home."""
        try:
            from .overlay_hit import BadgeSpot

            spot = BadgeSpot(kind)
            spot.clicked.connect(self._badge_clicked)
            hwnd = int(spot.winId())
            if self._native():
                win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
            self._register(spot, hwnd)
            if self._native():
                glass.hidden_from_capture(spot)
            self._badges[kind] = spot
            return spot
        except Exception:
            log.exception("a badge's click spot could not be created")
            return None

    def _sync_badge_spots(self, f) -> None:
        """Keep a click spot over each badge while the orb rests at home; hide the rest. A spot sits
        above the orb's own spot (it overlaps the orb's rim a little), so it is raised again whenever
        the orb's spot moved."""
        if self._headless:
            return
        home = self._at_home(f)
        for kind in ("allow_all", "private", "camera"):
            place = self.badge_placement(kind)
            mon = self._monitor(place[0]) if place is not None else None
            spot = self._badges.get(kind)
            if not home or mon is None:
                if spot is not None and spot.isVisible():
                    spot.hide()
                self._badge_rects.pop(kind, None)
                continue
            if spot is None:
                spot = self._make_badge_spot(kind)
                if spot is None:
                    continue
            x, y, w, h = place[1]  # type: ignore[index]
            px, py = mon.to_physical(x + w / 2.0, y + h / 2.0)
            size = round(spot.width() * mon.dpr)
            rect = (int(round(px - size / 2)), int(round(py - size / 2)), size, size)
            key = (rect, self._hit_rect)
            if key == self._badge_rects.get(kind) and spot.isVisible():
                continue
            self._badge_rects[kind] = key
            qscreen = self._qscreens.get(mon.key)
            handle = spot.windowHandle()
            if qscreen is not None and handle is not None and handle.screen() is not qscreen:
                handle.setScreen(qscreen)
            lx, ly = mon.to_local(rect[0], rect[1])
            spot.move(int(mon.qt_x + lx), int(mon.qt_y + ly))
            if not spot.isVisible():
                spot.show()
            spot.raise_()
            if self._native():
                hwnd = int(spot.winId())
                win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
                win32.set_window_rect(hwnd, *rect)
                win32.raise_topmost(hwnd)

    def _badge_clicked(self, kind: str) -> None:
        """A badge was clicked: Allow everything opens its place in Settings; private and the camera
        offer to turn themselves off (a small glass menu by the badge)."""
        b = self._ctx.bridge
        if kind == "allow_all":
            b.showSettingsRequested.emit("safety")
            return
        if kind == "private" and self.private_shown():
            self._offer_off(tr("Turn off private conversation"), lambda: b.privateRequested.emit("off"))  # tr: the one item of the menu a click on the shield badge by the orb opens
        elif kind == "camera" and self.camera_shown():
            self._offer_off(tr("Turn off the camera"), b.cameraOffRequested.emit)  # tr: the one item of the menu a click on the camera badge by the orb opens

    def _offer_off(self, text: str, turn_off: Callable[[], None]) -> None:
        """A small glass menu above the pointer with one item that turns the badge's mode off."""
        from . import shell_glass as SG

        if self._badge_menu is not None:
            self._badge_menu.close()
            self._badge_menu.deleteLater()
        menu = self._badge_menu = SG.GlassMenu()
        action = menu.addAction(text)
        action.triggered.connect(turn_off)
        pane_h = menu.sizeHint().height() - 2 * menu.M
        at = QCursor.pos()
        menu.popup_at(at - QPoint(0, pane_h + 10))

    def _mute_clicked(self) -> None:
        """The mute button was clicked: ask the controller; the look follows ``liveMuted``."""
        if self.mute_shown():
            self._ctx.bridge.muteToggleRequested.emit()

    def _mute_hovered(self, on: bool) -> None:
        self._mute_hover.to(1.0 if on else 0.0, self._clock(), theme.DUR_STATE if self._animate else 0.0)
        self._wake()

    def _mute_pressed(self, down: bool) -> None:
        if bool(down) != self._mute_press:
            self._mute_press = bool(down)
            self._wake()

    def _on_voice(self, mic: float, speaker: float) -> None:
        if self.orb.set_levels(mic, speaker) and (self.orb.state in ("hearing", "speaking") or not self._animate):
            self._wake()

    def _on_mic(self, level: float) -> None:
        if self.orb.set_mic(level) and (self.orb.state == "hearing" or not self._animate):
            self._wake()

    def _captions_on(self) -> bool:
        return bool(getattr(self._ctx.settings, "live_captions", True)) and self.orb.enabled

    def _on_caption(self, who: str, text: str, final: bool) -> None:
        if not self._captions_on() or (who == "voxling" and self.spoken.on):
            return
        if self.captions.update(str(who), str(text or ""), bool(final), self._clock()):
            self._wake()

    def _on_voice_caption(self, line: int, text: str, spoken: int, final: bool) -> None:
        """Voxling's words as the voice says them. Line -1: from now on they come this way (final: no longer)."""
        now = self._clock()
        if line < 0:
            (self.spoken.reset if final else self.spoken.begin)(now)
        elif not self._captions_on():
            self.spoken.passed(int(line), int(spoken))
        else:
            self.spoken.heard(int(line), str(text or ""), int(spoken), bool(final), now)
            self._wake()

    def _on_transcript(self, text: str, final: bool) -> None:
        """Hold-to-talk's transcript is the user's caption."""
        if not self._captions_on():
            return
        final = bool(final) or self.orb.task != "listening"
        self.captions.update("you", str(text or ""), final, self._clock())
        self._wake()

    def _on_target(self, x: int, y: int, label: str) -> None:
        self._refresh_environment()
        self.orb.set_target(float(x), float(y), str(label or ""), self._clock())
        self._wake()

    def _on_release(self) -> None:
        self.orb.release(self._clock())
        self._wake()

    def _on_bubble(self, text: str, ttl_ms: int) -> None:
        if not self.orb.enabled:
            return
        try:
            ttl = float(ttl_ms or 0)
        except (TypeError, ValueError):
            ttl = 0.0
        if ttl <= 0 and self.orb.state == "idle":
            ttl = IDLE_BUBBLE_MS
        self.say.say(str(text or ""), ttl, self._clock())
        self._wake()

    def _on_ink_draw(self, shape: str, params: list, ttl_ms: int) -> None:
        self._refresh_environment()
        self.ink.draw(str(shape), params, ttl_ms, self._clock())
        self._wake()

    def _on_ink_clear(self) -> None:
        self.ink.clear(self._clock())
        self._wake()

    def _on_settings_changed(self) -> None:
        now = self._clock()
        enabled = bool(self._ctx.settings.companion_enabled)
        if enabled != self.orb.enabled:
            self.orb.enabled = enabled
            self.orb.dirty = True
            if not enabled:
                self.say.clear(now)
                self.captions.clear(now)
                self.spoken.clear(now)
        if not getattr(self._ctx.settings, "live_captions", True):
            self.captions.clear(now)
            self.spoken.clear(now)
        self._set_palette(theme.palette(self._ctx.settings.theme))
        self._refresh_environment(force=True)
        self._update_capture()
        self._wake()

    def _on_language(self, _code: str = "") -> None:
        """The interface language changed. The overlay is never rebuilt, so
        every word it shows is laid out again: the label (translated at each
        layout), the pill (its buttons, question and direction) and the names
        screen readers hear. Captions and the say card are Voxling's own speech
        and keep their words; each keeps choosing its direction from its text."""
        self._blocks.clear()
        self.spoken.forget_layouts()
        for w in self._windows.values():
            w.retranslate()
        if self._hit is not None:
            self._hit.retranslate()
        if self._mute is not None:
            self._mute.retranslate()
        for spot in self._badges.values():
            spot.retranslate()
        if self._pill is not None:
            self._pill.retranslate()
            if self._pill.active:
                self._place_pill()
        self.orb.dirty = True
        self._wake()

    def _on_material(self, name: str) -> None:
        """The worker has new glass for an element (or lost it): repaint that element."""
        if name == "orb":
            self.orb.dirty = True
        self._wake()

    # ------------------------------------------------------------------ confirmation pill

    def _on_confirm_requested(self, request: dict) -> None:
        if not isinstance(request, dict) or not request.get("id"):
            log.warning("ignored a confirmation request without an id")
            return
        if guest_card.of(request) is not None:
            self._ask_guests(request)  # who is invited: a card with every guest and a box for an address, not the pill
            return
        self._refresh_environment()
        if self._pill is None:
            self._pill = ConfirmPill(self._pal, self._clock)
            self._pill.headless = self._headless
            self._pill.always.connect(self._on_pill_always)
            self._pill.answered.connect(self._on_pill_answered)
            self._pill_hidden = self._capture_source is not None  # review stills: a stand-in screen
            if not self._headless:
                hwnd = int(self._pill.winId())
                if self._native():
                    win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
                self._register(self._pill, hwnd)
                self._pill_hidden = self._native() and glass.capture_mode(self._pill) != "frosted"
        self._pill.animate = self._animate
        self._pill_request = dict(request)
        self._pill.present(self._pill_request, self._clock())
        self._update_home()
        self._place_pill()
        self._wake()

    def _ask_guests(self, request: dict) -> None:
        if self._guest_card is None:
            from .guest_card import GuestCard

            self._guest_card = GuestCard(self._ctx)
            self._guest_card.answered.connect(self._on_guests_answered)
        self._guest_card.ask(request)

    def _on_guests_answered(self, confirm_id: str, approved: bool) -> None:
        self._ctx.bridge.confirmAnswered.emit(confirm_id, bool(approved))

    def _on_confirm_resolved(self, confirm_id: str) -> None:
        if self._guest_card is not None:
            self._guest_card.resolved(str(confirm_id))
        if self._pill is not None and self._pill.request_id == str(confirm_id):
            self._pill.dismiss(self._clock())
            self._wake()

    def _on_pill_always(self, confirm_id: str) -> None:
        """"Always allow" was pressed on the pill: said before its yes goes out (``core.standing``)."""
        self._ctx.bridge.confirmAlways.emit(confirm_id)

    def _on_pill_answered(self, confirm_id: str, approved: bool) -> None:
        self._ctx.bridge.confirmAnswered.emit(confirm_id, bool(approved))
        # Hide at once; the controller's confirmResolved then finds nothing to do.
        if self._pill is not None and self._pill.request_id == confirm_id:
            self._pill.dismiss(self._clock())
        self._wake()

    def _place_pill(self) -> None:
        pill, request = self._pill, self._pill_request
        if pill is None or request is None or not self._screens:
            return
        x, y = request.get("x"), request.get("y")
        target: Point | None = None
        mon: Monitor | None = None
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (x, y)):
            mon = self._screens.monitor_at(float(x), float(y))
            if mon is not None:
                target = mon.to_local(float(x), float(y))
        self._pill_targeted = target is not None
        if mon is None:
            mon = self.home_monitor() or self._active_monitor()
        if mon is None:
            return
        pill.set_room(mon.work_bounds()[2] - 2 * PILL_MARGIN - 2.0)  # long questions (and languages) wrap to stay on the display
        box = place_pill(target, pill.visual_size(), mon.work_bounds(), margin=PILL_MARGIN, bottom_offset=PILL_ABOVE_HOME)
        box = (float(math.floor(box[0])), float(math.floor(box[1])), box[2], box[3])  # widgets sit on whole DIPs
        self._pill_place = (mon, box)
        if self._headless:
            return
        hwnd = int(pill.winId())
        qscreen = self._qscreens.get(mon.key)
        handle = pill.windowHandle()
        if qscreen is not None and handle is not None and handle.screen() is not qscreen:
            handle.setScreen(qscreen)
        pill.move(int(mon.qt_x + box[0] - PILL_MARGIN), int(mon.qt_y + box[1] - PILL_MARGIN))
        if not pill.isVisible():
            pill.show()
        if self._native():
            win32.ensure_ex_style(hwnd, win32.PILL_EX_STYLE)
            wx, wy = mon.to_physical(box[0] - PILL_MARGIN, box[1] - PILL_MARGIN)
            ww, wh = pill.width() * mon.dpr, pill.height() * mon.dpr
            rect = win32.window_rect(hwnd)
            want = (int(round(wx)), int(round(wy)), int(round(ww)), int(round(wh)))
            if rect is not None and (
                abs(rect[0] - want[0]) > 1 or abs(rect[1] - want[1]) > 1
                or abs((rect[2] - rect[0]) - want[2]) > 1 or abs((rect[3] - rect[1]) - want[3]) > 1
            ):
                win32.set_window_rect(hwnd, *want)
            win32.raise_topmost(hwnd)

    # ------------------------------------------------------------------ the frame clock

    def _wake(self) -> None:
        """Something changed: step now unless the frame clock is about to."""
        if not self._started:
            return
        if self._timer.isActive() and self._timer.interval() <= self._frame_ms:
            return
        self.tick()

    def tick(self) -> None:
        """Advance every animation to now, repaint what changed, and decide
        when (or whether) to wake again."""
        now = self._now = self._clock()
        self.frames += 1
        wake: Wake = self.orb.advance(now)
        wake = soonest(wake, self.captions.advance(now))
        wake = soonest(wake, self.spoken.advance(now))
        wake = soonest(wake, self.say.advance(now))
        wake = soonest(wake, self.ink.advance(now))
        if self._pill is not None:
            wake = soonest(wake, self._pill.advance(now))
        wake = soonest(wake, self._layout(now))
        self._invalidate(now)
        self._schedule(wake)

    def _schedule(self, wake: Wake) -> None:
        if wake is None or not self._started:
            self._timer.stop()
            return
        interval = self._frame_ms if wake <= self._frame_ms else int(math.ceil(wake))
        if not self._timer.isActive() or self._timer.interval() != interval:
            self._timer.start(interval)

    # ------------------------------------------------------------------ layout

    def _block(self, kind: str, text: str, room: float = 1e9) -> TextBlock:
        """Text laid out for one element; ``room`` is the widest the element may be on its display."""
        key = (kind, text, round(room))
        block = self._blocks.get(key)
        if block is None:
            if len(self._blocks) > 64:
                self._blocks.clear()
            if kind == "label":
                block = layout_text(text, label_font(), min(LABEL_MAX_W, room) - 2 * LABEL_PAD_X, 2)
            elif kind == "voxling":
                block = layout_tail(text, caption_font(), min(CAPTION_MAX_W, room) - 2 * CAPTION_PAD_X, 2)
            elif kind == "you":
                block = layout_tail(text, you_font(), min(YOU_MAX_W, room) - 2 * YOU_PAD_X, 1)
            else:
                block = layout_text(text, say_font(), min(SAY_MAX_W, room) - 2 * (SAY_PAD + SAY_WELL_PAD), SAY_MAX_LINES)
            self._blocks[key] = block
        return block

    def _grown_size(self, name: str, size: tuple[float, float], fresh: bool, now: float) -> tuple[tuple[float, float], bool]:
        """A caption's size this frame: it grows to fit its words (and starts as wide as the orb)."""
        tw, th = self._sizes.get(name, (None, None))
        if tw is None or fresh:
            start_w = min(size[0], ORB_D) if self._animate else size[0]
            tw, th = Tween(start_w), Tween(size[1])
            self._sizes[name] = (tw, th)
        dur = WIDTH_MS if self._animate else 0.0
        if tw.target != size[0]:
            tw.to(size[0], now, dur)
        if th.target != size[1]:
            th.to(size[1], now, dur)
        return (tw.value(now), th.value(now)), (tw.active(now) or th.active(now))

    def _layout(self, now: float) -> Wake:
        """Place the label, the captions and the say card; keep each glass element's capture region."""
        wake: Wake = None
        self._texts = {}
        o = self.orb
        f = self._frame = o.frame(now) if o.visible(now) else None
        self._sync_hit_spot(f)
        self._orb_mon = self._screens.monitor_at(f.x, f.y) if f is not None else None
        home_mon = self.home_monitor()

        avoid_on: dict[int, list[Box]] = {}

        def avoid(key: int, box: Box) -> None:
            avoid_on.setdefault(key, []).append(grow(box, 4.0))

        wake = soonest(wake, self._layout_mute(f, now))
        mute_avoid: list[Box] = []
        if self._mute_place is not None:
            avoid(*self._mute_place)
            mute_avoid = [grow(self._mute_place[1], 4.0)]

        if f is not None and self._orb_mon is not None:
            m = self._orb_mon
            cx, cy = m.to_local(f.x, f.y)
            r = orb_outer_radius(f)
            avoid(m.key, (cx - r, cy - r, 2 * r, 2 * r))
        # The camera badge rides on the orb's rim for as long as the conversation sees the webcam.
        self._camera_place = None
        if o.camera and f is not None and self._orb_mon is not None:
            m = self._orb_mon
            box = clamp_box(camera_badge_box(f, m, rtl=i18n.is_rtl()), inset(m.work_bounds(), 2.0))
            self._camera_place = (m.key, snap_box(box, m.dpr))
            avoid(*self._camera_place)
        # The private badge rides on the other side of the rim while a private conversation is on.
        self._private_place = None
        if o.private and f is not None and self._orb_mon is not None:
            m = self._orb_mon
            box = clamp_box(private_badge_box(f, m, rtl=i18n.is_rtl()), inset(m.work_bounds(), 2.0))
            self._private_place = (m.key, snap_box(box, m.dpr))
            avoid(*self._private_place)
        # The Allow everything badge rides on the lower rim for as long as Voxling acts without asking.
        self._allow_all_place = None
        if o.allow_all and f is not None and self._orb_mon is not None:
            m = self._orb_mon
            box = clamp_box(allow_all_badge_box(f, m, rtl=i18n.is_rtl()), inset(m.work_bounds(), 2.0))
            self._allow_all_place = (m.key, snap_box(box, m.dpr))
            avoid(*self._allow_all_place)
        self._sync_badge_spots(f)
        if self._pill_place is not None and self._pill is not None and self._pill.active:
            avoid(self._pill_place[0].key, self._pill_place[1])

        # The label: what Voxling is about to act on, beside the ring; or a state that needs words.
        # The words come from the controller and planner in English: shown through tr (a
        # catalogue entry is used when one exists), here at each layout, so they never stay
        # in an old language. The label keeps its own text's direction (and side of the orb).
        text = tr(o.label_text()) if f is not None else ""
        pill_up = self._pill is not None and self._pill.active
        if text and pill_up and ((o.pin is not None and self._pill_targeted) or o.state == "paused"):
            text = ""  # the pill already says what is about to happen and that Voxling is waiting
        if text and f is not None and self._orb_mon is not None:
            m = self._orb_mon
            block = self._block("label", text, m.work_bounds()[2] - 16.0)
            anchor = m.to_local(f.x, f.y)
            order = ("w", "e", "s", "n") if block.rtl else ("e", "w", "s", "n")
            near = mute_avoid if self._mute_place is not None and self._mute_place[0] == m.key else []
            if self._camera_place is not None and self._camera_place[0] == m.key:
                near = [*near, grow(self._camera_place[1], 4.0)]
            if self._private_place is not None and self._private_place[0] == m.key:
                near = [*near, grow(self._private_place[1], 4.0)]
            if self._allow_all_place is not None and self._allow_all_place[0] == m.key:
                near = [*near, grow(self._allow_all_place[1], 4.0)]
            box, _ = place_box(anchor, label_size(block), m.work_bounds(), gap=orb_outer_radius(f) + LABEL_GAP, order=order,
                               avoid=near)
            box = snap_box(box, m.dpr)
            opacity = f.opacity * o.attach.value(now)
            if opacity > 0.0:
                self._texts["label"] = _Text("label", m.key, box, block, opacity, 0.0)
                avoid(m.key, box)

        # Captions flow up out of the resting orb: Voxling's line, then the user's above it.
        if home_mon is not None and o.home is not None and o.enabled:
            m = home_mon
            ax, ay = m.to_local(*o.home)
            area = inset(m.work_bounds(), 8.0)
            bottom = ay - ORB_D / 2.0 - CAPTION_GAP
            for who in ("voxling", "you"):
                line = self.captions.line(who)
                said = self.spoken.frame(now, min(CAPTION_MAX_W, area[2]) - 2 * CAPTION_PAD_X) if who == "voxling" else None
                opacity = self.spoken.opacity(now) if said is not None else line.opacity(now)
                block: TextBlock | SpokenBlock
                if said is not None:
                    self._sizes.pop(who, None)
                    block = said
                    w, h = spoken_size(said)
                    if self.spoken.moving(now):
                        wake = 0.0
                elif not line.text or opacity <= 0.0:
                    self._sizes.pop(who, None)
                    continue
                else:
                    block = self._block(who, line.text, area[2])
                    size = caption_size(block, who == "you")
                    (w, h), growing = self._grown_size(who, size, opacity < 0.02 and line.fade.target > 0, now)
                    if growing:
                        wake = 0.0
                box = clamp_box((ax - w / 2.0, bottom - h, w, h), area)
                for a in avoid_on.get(m.key, []):
                    if boxes_overlap(box, a):  # step up past the pill (or anything else) in the way
                        box = clamp_box((box[0], a[1] - h - 4.0, w, h), area)
                box = snap_box(box, m.dpr)
                rise = (1.0 - opacity) * CAPTION_RISE if self._animate else 0.0
                self._texts[who] = _Text(who, m.key, box, block, opacity, rise)
                avoid(m.key, box)
                bottom = box[1] - CAPTION_GAP * 0.6

        # The say card: beside the ring while acting on a target, else above everything at home.
        if self.say.text and self.say.opacity(now) > 0.0:
            m = self._orb_mon if (o.pin is not None and self._orb_mon is not None and f is not None) else home_mon
            if m is not None:
                block = self._block("say", self.say.text, m.work_bounds()[2] - 16.0)
                size = say_size(block)
                if o.pin is not None and f is not None and m is self._orb_mon:
                    anchor = m.to_local(f.x, f.y)
                    box, _ = place_box(
                        anchor, size, m.work_bounds(), gap=orb_outer_radius(f) + LABEL_GAP, order=("s", "n", "e", "w"),
                        along=0.9 if block.rtl else 0.1, avoid=avoid_on.get(m.key, []), margin=10.0,
                    )
                else:
                    ax, ay = m.to_local(*o.home) if o.home is not None else (m.lw / 2.0, m.lh)
                    tops = [b[1] for b in avoid_on.get(m.key, []) if abs((b[0] + b[2] / 2.0) - ax) < SAY_MAX_W]
                    top = min(tops + [ay - ORB_D / 2.0 - CAPTION_GAP])
                    box = clamp_box((ax - size[0] / 2.0, top - CAPTION_GAP * 0.6 - size[1], *size), inset(m.work_bounds(), 8.0))
                box = snap_box(box, m.dpr)
                opacity = self.say.opacity(now)
                rise = (1.0 - opacity) * CAPTION_RISE if self._animate else 0.0
                self._texts["say"] = _Text("say", m.key, box, block, opacity, rise)

        wake = soonest(wake, self._keep_regions(now))
        return wake

    def _mute_wanted(self, f) -> bool:
        """The mute button shows while a conversation is on, the setting is on and the orb rests at home."""
        return (
            self.orb.live not in ("off", "error")
            and bool(getattr(self._ctx.settings, "live_mute_button", True))
            and self._at_home(f)
        )

    def _layout_mute(self, f, now: float) -> Wake:
        """Place the mute button beside the resting orb, on the leading side (the
        left, or the right while the interface reads right to left), centred on
        the orb's height; fade it in and out."""
        want = self._mute_wanted(f)
        target = 1.0 if want else 0.0
        if self._mute_fade.target != target:
            dur = (theme.DUR_STATE if want else theme.DUR_STATE * 0.66) if self._animate else 0.0
            self._mute_fade.to(target, now, dur)
        m = self.home_monitor()
        if want and m is not None and self.orb.home is not None:
            ax, ay = m.to_local(*self.orb.home)
            lead = 1.0 if i18n.is_rtl() else -1.0
            cx = ax + lead * MUTE_OFFSET
            box = clamp_box((cx - MUTE_D / 2.0, ay - MUTE_D / 2.0, MUTE_D, MUTE_D), inset(m.work_bounds(), 4.0))
            self._mute_place = (m.key, snap_box(box, m.dpr))
        elif self._mute_fade.value(now) <= 0.0:
            self._mute_place = None
            self._mute_press = False
        self._sync_mute_spot(want)
        if self._mute_fade.active(now) or self._mute_hover.active(now):
            return 0.0
        return None

    def _keep_regions(self, now: float) -> Wake:
        """Each glass element showing keeps a capture region; the rest give theirs back."""
        want: dict[str, tuple[Monitor, Box, float, str]] = {}
        f, m = self._frame, self._orb_mon
        if f is not None and m is not None:
            resting = self.orb.state == "idle" and not self.orb.in_flight
            want["orb"] = (m, orb_glass_box(f, m), CAPTURE_IDLE_MS if resting else CAPTURE_ORB_MS, "thin")
        for name, t in self._texts.items():
            mon = self._monitor(t.key)
            if mon is not None:
                level = "regular" if name == "say" else "thin"
                want[name] = (mon, t.box, CAPTURE_SAY_MS if name == "say" else CAPTURE_TEXT_MS, level)
        if self._mute_place is not None:
            mon = self._monitor(self._mute_place[0])
            if mon is not None:
                want["mute"] = (mon, self._mute_place[1], CAPTURE_IDLE_MS, "thin")
        if self._pill is not None and self._pill.active and self._pill_place is not None and self._pill_hidden:
            want["pill"] = (self._pill_place[0], self._pill_place[1], CAPTURE_TEXT_MS, "regular")
        for name in list(self.capture.regions):
            if name not in want:
                self.capture.remove(name)
                self._clarity.pop(name, None)
        wake: Wake = None
        for name, (mon, box, interval, level) in want.items():
            phys = mon.box_to_physical(box)
            if name in ("voxling", "you"):
                # Capture the caption's full width, not the width it is growing through.
                full = caption_size(self._texts[name].block, name == "you")
                cx = phys[0] + phys[2] / 2.0
                # A caption that follows the voice stands on its lower edge and grows up.
                top = phys[1] + phys[3] - full[1] * mon.dpr if isinstance(self._texts[name].block, SpokenBlock) else phys[1]
                phys = (cx - full[0] * mon.dpr / 2.0, top, full[0] * mon.dpr, full[1] * mon.dpr)
            self.capture.set_region(name, phys, mon.dpr, interval, level)
            mat = self.capture.material(name)
            clear = self.capture.enabled and mat is not None and mat.dpr == mon.dpr and covers(mat, phys, 1.0)
            tw = self._clarity.get(name)
            if tw is None:
                tw = self._clarity[name] = Tween(1.0 if clear and not self._animate else 0.0)
            target = 1.0 if clear else 0.0
            if tw.target != target:
                tw.to(target, now, CLARITY_MS if self._animate else 0.0)
            if tw.active(now):
                wake = 0.0
                if name == "orb":
                    self.orb.dirty = True
        if self._pill is not None and "pill" in want:
            mon, box = self._pill_place  # type: ignore[misc]
            self._pill.set_material(self._placed("pill", mon, -box[0] + PILL_MARGIN, -box[1] + PILL_MARGIN), self._clarity_of("pill"))
        elif self._pill is not None:
            self._pill.set_material(None, 0.0)
        return wake

    def _clarity_of(self, name: str) -> float:
        t = self._clarity.get(name)
        return t.value(self._now) if t is not None else 0.0

    def _placed(self, name: str, mon: Monitor, dx: float = 0.0, dy: float = 0.0) -> Placed | None:
        mat = self.capture.material(name) if self.capture.enabled else None
        if mat is None or mat.dpr != mon.dpr:
            return None
        x, y, w, h = mon.box_to_local(mat.box)
        return Placed(mat, QRectF(x + dx, y + dy, w, h))

    # ------------------------------------------------------------------ painting

    def _items(self, mon: Monitor, now: float) -> dict[str, tuple[Box, object]]:
        """What is on one display this frame: name -> (box to repaint, signature)."""
        items: dict[str, tuple[Box, object]] = {}
        area = mon.bounds()
        f = self._frame
        if f is not None:
            box = orb_bounds(f, mon)
            if boxes_overlap(box, area):
                items["orb"] = (box, None)
        for name, t in self._texts.items():
            if t.key != mon.key:
                continue
            mat = self.capture.material(name)
            pad = GLASS_PAD + 4.0 + CAPTION_RISE
            said = isinstance(t.block, SpokenBlock)
            items[name] = (
                grow(t.box, pad),
                (t.box, t.block.key if said else id(t.block), round(t.opacity, 3), round(t.rise, 2),
                 mat.version if mat else 0, round(self._clarity_of(name), 3), self._pal.name),
            )
            words = fading_box(t.box, t.block) if said else None
            if words is not None:  # a word fading in repaints only itself
                items["words"] = (words, t.block.fading)
        mp = self._mute_place
        if mp is not None and mp[0] == mon.key:
            fade = self._mute_fade.value(now)
            if fade > 0.0:
                mat = self.capture.material("mute")
                items["mute"] = (
                    grow(mp[1], MUTE_SHADOW_PAD),
                    (mp[1], round(fade, 3), round(self.orb.mute.value(now), 3), round(self._mute_hover.value(now), 3),
                     self._mute_press, mat.version if mat else 0, round(self._clarity_of("mute"), 3), self._pal.name),
                )
        cp = self._camera_place
        if cp is not None and cp[0] == mon.key and f is not None:
            items["camera"] = (grow(cp[1], 3.0), (cp[1], round(f.opacity, 3)))
        pp = self._private_place
        if pp is not None and pp[0] == mon.key and f is not None:
            items["private"] = (grow(pp[1], 3.0), (pp[1], round(f.opacity, 3)))
        ap = self._allow_all_place
        if ap is not None and ap[0] == mon.key and f is not None:
            items["allow_all"] = (grow(ap[1], 3.0), (ap[1], round(f.opacity, 3)))
        for item in self.ink.items:
            box = ink_bounds(item, mon)
            if boxes_overlap(box, area):
                items[f"ink{item.id}"] = (box, item.fade_t0 is None)
        return items

    def _invalidate(self, now: float) -> None:
        """Ask each window to repaint only what changed, and show or hide it."""
        o = self.orb
        changed_ink = {f"ink{item.id}" for item in self.ink.changed}
        self.dirty_log = {}
        for mon in self._screens.monitors:
            key = mon.key
            current = self._items(mon, now)
            previous = self._rects.get(key, {})
            dirty: list[Box] = []
            for name in set(current) | set(previous):
                cur, old = current.get(name), previous.get(name)
                changed = (
                    cur is None
                    or old is None
                    or cur[1] != old[1]
                    or cur[0] != old[0]
                    or (name == "orb" and o.dirty)
                    or name in changed_ink
                )
                if not changed:
                    continue
                for entry in (cur, old):
                    if entry is not None and entry[0] not in dirty:
                        dirty.append(entry[0])
            self._rects[key] = current
            if dirty:
                self.dirty_log[key] = dirty
            w = self._windows.get(key)
            if w is None:
                continue
            for box in dirty:
                w.update(_qbox(box))
            if current and not w.isVisible():
                w.show()
                if self._pill is not None and self._pill.isVisible() and self._native():
                    win32.raise_topmost(int(self._pill.winId()))  # the pill stays above the overlay
            elif not current and w.isVisible():
                w.hide()
        o.dirty = False
        self.captions.dirty = False
        self.say.dirty = False
        self.ink.changed.clear()

    def paint_display(self, p: QPainter, key: int, clip: QRect | None = None) -> None:
        mon = self._monitor(key)
        if mon is not None:
            self.paint(p, mon, clip)

    def paint(self, p: QPainter, mon: Monitor, clip: QRect | None = None) -> None:
        """Paint one display's share of the overlay, in its local DIPs."""
        started = time.perf_counter()
        now = self._now
        dark = self.dark
        area = (clip.x(), clip.y(), clip.width(), clip.height()) if clip is not None else None

        def wanted(box: Box) -> bool:
            return area is None or boxes_overlap(box, area)

        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        for item in self.ink.items:
            if wanted(ink_bounds(item, mon)):
                paint_ink(p, item, mon, self._pal, now)
        f = self._frame
        if f is not None and wanted(orb_bounds(f, mon)):
            on_own = self._orb_mon is not None and self._orb_mon.key == mon.key
            paint_orb(
                p, f, mon, dark=dark, placed=self._placed("orb", mon) if on_own else None,
                clarity=self._clarity_of("orb") if on_own else 0.0,
            )
        cp = self._camera_place
        if cp is not None and cp[0] == mon.key and f is not None and wanted(grow(cp[1], 3.0)):
            paint_camera_badge(p, cp[1], opacity=f.opacity)
        pp = self._private_place
        if pp is not None and pp[0] == mon.key and f is not None and wanted(grow(pp[1], 3.0)):
            paint_private_badge(p, pp[1], opacity=f.opacity)
        ap = self._allow_all_place
        if ap is not None and ap[0] == mon.key and f is not None and wanted(grow(ap[1], 3.0)):
            paint_allow_all_badge(p, ap[1], opacity=f.opacity)
        mp = self._mute_place
        if mp is not None and mp[0] == mon.key and wanted(grow(mp[1], MUTE_SHADOW_PAD)):
            paint_mute_button(
                p, mp[1], pal=self._pal, muted=self.orb.mute.value(now), hover=self._mute_hover.value(now),
                press=1.0 if self._mute_press else 0.0, placed=self._placed("mute", mon), clarity=self._clarity_of("mute"),
                opacity=self._mute_fade.value(now),
            )
        text_color, muted = text_colors(self._pal)
        for name in ("label", "you", "voxling", "say"):
            t = self._texts.get(name)
            if t is None or t.key != mon.key or not wanted(grow(t.box, GLASS_PAD + CAPTION_RISE)):
                continue
            placed, clarity = self._placed(name, mon), self._clarity_of(name)
            if isinstance(t.block, SpokenBlock):
                paint_spoken(p, t.box, t.block, dark=dark, color=text_color, placed=placed, clarity=clarity,
                             opacity=t.opacity, rise=t.rise)
                continue
            if name == "say":
                paint_say(p, t.box, t.block, pal=self._pal, placed=placed, clarity=clarity, opacity=t.opacity, rise=t.rise)
                continue
            if name == "label":
                pad = (LABEL_PAD_X, LABEL_PAD_Y)
            elif name == "you":
                pad = (YOU_PAD_X, YOU_PAD_Y)
            else:
                pad = (CAPTION_PAD_X, CAPTION_PAD_Y)
            p.save()
            if name in ("voxling", "you"):
                p.setClipRect(QRectF(t.box[0] - GLASS_PAD, t.box[1] - GLASS_PAD, t.box[2] + 2 * GLASS_PAD, t.box[3] + 2 * GLASS_PAD + CAPTION_RISE))
            paint_text_glass(
                p, t.box, t.block, pal=self._pal, color=muted if name == "you" else text_color, placed=placed,
                clarity=clarity, opacity=t.opacity, pad=pad, radius=CAPTION_RADIUS if name == "voxling" else 1e9,
                rise=t.rise, clip_text=name in ("voxling", "you"),
            )
            p.restore()
        self.paint_count += 1
        self.paint_ms += (time.perf_counter() - started) * 1000.0
