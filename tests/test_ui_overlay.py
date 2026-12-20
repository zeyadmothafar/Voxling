"""Tests for the overlay: coordinates, motion, placement, the orb's states, levels,
captions, the pill, repaint economy and the glass's capture regions.

Everything runs on Qt's offscreen platform (asked for on the QApplication, not
through the environment, so child processes of other tests are not affected)
with a hand-stepped clock. No real window is shown and no real input is posted.
"""
from __future__ import annotations

import math
import sys

import pytest
from PIL import Image
from PySide6.QtCore import QEvent, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from voxling.core.config import Settings
from voxling.ui import overlay_win32 as win32
from voxling.ui import theme
from voxling.ui.bridge import COMPANION_STATES, LIVE_STATES, AppContext, Bridge
from voxling.ui.overlay import CAPTURE_IDLE_MS, CAPTURE_ORB_MS, CAPTURE_TEXT_MS, Overlay
from voxling.ui.overlay_geometry import (
    HOME_GAP,
    Flight,
    Monitor,
    QtScreenInfo,
    ScreenMap,
    Tween,
    box_contains,
    box_inside,
    boxes_overlap,
    build_monitors,
    cubic_bezier,
    ease_flight,
    ease_in_out_cubic,
    ease_out,
    ease_out_cubic,
    flight_control,
    flight_duration,
    home_point,
    inset,
    is_rtl,
    place_box,
    place_pill,
)
from voxling.ui.overlay_model import (
    CAPTION_LINGER_MS,
    DONE_LINGER_MS,
    IDLE_D,
    INK_DRAW_MS,
    INK_FADE_MS,
    LOOKS,
    ORB_D,
    SHAKE_MS,
    VISUAL_STATES,
    BubbleModel,
    CaptionModel,
    InkModel,
    LevelFollower,
    OrbModel,
    frame_interval,
    parse_ink,
    resolve_state,
)
from voxling.ui.overlay_paint import (
    CAPTION_MAX_W,
    caption_font,
    layout_tail,
    layout_text,
    orb_bounds,
    orb_outer_radius,
)
from voxling.ui.overlay_pill import MARGIN as PILL_MARGIN
from voxling.ui.overlay_pill import ConfirmPill, primary_text
from voxling.ui.overlay_win32 import MonitorRect


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    yield app


@pytest.fixture
def offscreen(qapp):
    """For tests that create real overlay windows: never on the real screen."""
    if qapp.platformName() != "offscreen":
        pytest.skip("these tests create overlay windows; they only run on Qt's offscreen platform")
    return qapp


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """These tests read English: "Follow Windows" means English here whatever
    this PC's display language is, and no test leaves another language behind."""
    from voxling.ui import i18n

    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    monkeypatch.delenv(i18n.PSEUDO_ENV, raising=False)
    i18n.set_language("en")
    yield
    i18n.set_language("en")


# The PC this was built on: 2560x1440 at 125 % (primary) and 1920x1080 at 100 % to its left.
PRIMARY = Monitor(r"\\.\DISPLAY1", 0, 0, 2560, 1440, 1.25, work=(0.0, 0.0, 2048.0, 1112.0), primary=True, key=0)
LEFT = Monitor(r"\\.\DISPLAY2", -1920, 0, 1920, 1080, 1.0, work=(0.0, 0.0, 1920.0, 1040.0), qt_x=-1920, key=1)
TWO = [PRIMARY, LEFT]


class Clock:
    def __init__(self, t: float = 10_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def desk_source(box):
    """A stand-in for the screen behind the glass: a gradient, so a capture is never blank."""
    x, y, w, h = box
    im = Image.linear_gradient("L").resize((max(1, w), max(1, h))).convert("RGB")
    return im


class Rig:
    """A headless overlay with a clock and a pointer we control."""

    def __init__(self, monitors=None, animations=True, pointer=(400.0, 300.0), settings: Settings | None = None,
                 source=None):
        self.clock = Clock()
        self.pointer: list[float] | None = list(pointer)
        self.settings = settings or Settings()
        self.registered: list[int] = []
        self.bridge = Bridge()
        self.ctx = AppContext(settings=self.settings, secrets=None, bridge=self.bridge)  # type: ignore[arg-type]
        self.ctx.register_window = self.registered.append
        self.answers: list[tuple[str, bool]] = []
        self.bridge.confirmAnswered.connect(lambda cid, ok: self.answers.append((cid, ok)))
        self.overlay = Overlay(
            self.ctx,
            clock=self.clock,
            pointer=lambda: tuple(self.pointer) if self.pointer is not None else None,
            monitors=TWO if monitors is None else monitors,
            animations=animations,
            capture_source=source,
        )
        if source is not None:
            self.overlay.capture._clock = lambda: self.clock.t / 1000.0
        self.overlay.start()
        self.orb = self.overlay.orb

    def run(self, ms: float, step: float = 8.0, mic: float | None = None, spk: float | None = None) -> None:
        end = self.clock.t + ms
        while self.clock.t < end:
            self.clock.t = min(end, self.clock.t + step)
            if mic is not None or spk is not None:
                self.bridge.voiceLevel.emit(mic or 0.0, spk or 0.0)
            self.overlay.capture.pump(force=False)
            self.overlay.tick()

    def settle(self, limit_ms: float = 20_000.0) -> None:
        """Step until the overlay asks for no more frames."""
        end = self.clock.t + limit_ms
        self.overlay.tick()
        while self.overlay.timer_active and self.clock.t < end:
            self.clock.t += max(1.0, min(float(self.overlay._timer.interval()), 250.0))
            self.overlay.capture.pump(force=False)
            self.overlay.tick()

    def frame(self):
        return self.orb.frame(self.clock.t)

    def close(self) -> None:
        self.overlay.stop()


@pytest.fixture
def rig(qapp):
    r = Rig()
    yield r
    r.close()


HOME_PRIMARY = PRIMARY.to_physical(1024.0, 1112.0 - HOME_GAP - ORB_D / 2)


# --------------------------------------------------------------------------- coordinates


def test_physical_point_maps_to_the_right_display_and_local_dips():
    screens = ScreenMap(TWO)
    m, lx, ly = screens.locate(1280, 720)
    assert m is PRIMARY and (lx, ly) == (1024.0, 576.0)  # 125 %: local = physical / 1.25
    m, lx, ly = screens.locate(-1920, 0)
    assert m is LEFT and (lx, ly) == (0.0, 0.0)
    m, lx, ly = screens.locate(-1, 1079)
    assert m is LEFT and (lx, ly) == (1919.0, 1079.0)  # 100 %: one to one
    m, lx, ly = screens.locate(0, 0)
    assert m is PRIMARY and (lx, ly) == (0.0, 0.0)
    m, lx, ly = screens.locate(2559, 1439)
    assert m is PRIMARY and lx == pytest.approx(2047.2) and ly == pytest.approx(1151.2)
    assert PRIMARY.box_to_physical(PRIMARY.box_to_local((100.0, 50.0, 30.0, 20.0))) == pytest.approx((100.0, 50.0, 30.0, 20.0))


def test_mapping_round_trips_on_every_display():
    for m in (PRIMARY, LEFT, Monitor("up", -300, -2160, 3840, 2160, 2.0), Monitor("frac", 2560, 200, 2880, 1800, 1.75)):
        for px, py in ((m.x, m.y), (m.x + 17, m.y + 911), (m.x + m.w - 1, m.y + m.h - 1)):
            lx, ly = m.to_local(px, py)
            assert 0 <= lx < m.lw and 0 <= ly < m.lh
            bx, by = m.to_physical(lx, ly)
            assert (round(bx), round(by)) == (px, py)


def test_point_outside_every_display_goes_to_the_nearest():
    screens = ScreenMap(TWO)
    assert screens.monitor_at(-1000, 1300) is LEFT  # below the shorter left display
    assert screens.monitor_at(5000, 100) is PRIMARY
    assert screens.monitor_at(-5000, -50) is LEFT
    assert ScreenMap([]).monitor_at(0, 0) is None and ScreenMap([]).locate(0, 0) is None


def test_build_monitors_matches_by_handle_then_name_then_geometry():
    win = [
        MonitorRect(r"\\.\DISPLAY1", 0, 0, 2560, 1440, 0, 0, 2560, 1390, True, 101),
        MonitorRect(r"\\.\DISPLAY2", -1920, 0, 0, 1080, -1920, 0, 0, 1040, False, 202),
    ]
    qt = [
        QtScreenInfo("Dell S2417DG", 0, 0, 2048, 1152, 1.25, (0, 0, 2048, 1112), True, 101),
        QtScreenInfo("DELL P2419H", -1920, 0, 1920, 1080, 1.0, (-1920, 0, 1920, 1040), False, 202),
    ]
    by_handle = build_monitors(win, qt)
    assert [(m.x, m.y, m.w, m.h, m.dpr) for m in by_handle] == [(0, 0, 2560, 1440, 1.25), (-1920, 0, 1920, 1080, 1.0)]
    assert by_handle[0].work == (0.0, 0.0, 2048.0, 1112.0)
    by_name = build_monitors(win, [q._replace(handle=0, name=w.name.upper()) for q, w in zip(qt, win)])
    assert [(m.x, m.w) for m in by_name] == [(0, 2560), (-1920, 1920)]
    by_geometry = build_monitors(win, [q._replace(handle=0) for q in qt])
    assert [(m.x, m.y, m.w, m.h) for m in by_geometry] == [(0, 0, 2560, 1440), (-1920, 0, 1920, 1080)]


def test_build_monitors_falls_back_to_qt_geometry_without_win32():
    qt = [
        QtScreenInfo("a", 0, 0, 2048, 1152, 1.25, (0, 0, 2048, 1112), True),
        QtScreenInfo("b", -1920, -200, 1920, 1080, 1.0, (-1920, -200, 1920, 1040), False),
        QtScreenInfo("c", 2560, 0, 1280, 720, 1.5, None, False),
    ]
    mons = build_monitors([], qt)
    assert [(m.x, m.y, m.w, m.h) for m in mons] == [(0, 0, 2560, 1440), (-1920, -200, 1920, 1080), (2560, 0, 1920, 1080)]
    assert mons[2].work is None and mons[2].work_bounds() == (0.0, 0.0, 1280.0, 720.0)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 only")
@pytest.mark.desktop
def test_win32_monitor_enumeration_is_sane():
    mons = win32.enum_monitors()
    assert mons, "Windows always has at least one monitor"
    assert sum(1 for m in mons if m.primary) == 1
    for m in mons:
        assert m.right > m.left and m.bottom > m.top
        assert m.left <= m.work_left < m.work_right <= m.right
    assert isinstance(win32.client_animations_enabled(), bool)
    assert win32.OVERLAY_EX_STYLE == 0x08080020 | 0x80
    assert win32.monitor_rect_of_window(0) is None


# --------------------------------------------------------------------------- the orb's home


@pytest.mark.parametrize("mon", [PRIMARY, LEFT], ids=["primary-125", "left-negative-x"])
def test_home_is_bottom_centre_just_above_the_work_area(mon):
    x, y = home_point(mon)
    lx, ly = mon.to_local(x, y)
    wx, wy, ww, wh = mon.work_bounds()
    assert lx == pytest.approx(wx + ww / 2)
    assert ly + ORB_D / 2 == pytest.approx(wy + wh - HOME_GAP), "the full-size orb sits 28 px above the taskbar"
    assert mon.contains(x, y)


@pytest.mark.parametrize("edge", ["bottom", "top", "left", "right"])
def test_home_follows_the_taskbar_to_any_edge(edge):
    work = {
        "bottom": (0.0, 0.0, 1920.0, 1040.0),
        "top": (0.0, 40.0, 1920.0, 1040.0),
        "left": (62.0, 0.0, 1858.0, 1080.0),
        "right": (0.0, 0.0, 1858.0, 1080.0),
    }[edge]
    m = Monitor("x", -1920, 0, 1920, 1080, 1.0, work=work)
    lx, ly = m.to_local(*home_point(m))
    assert lx == pytest.approx(work[0] + work[2] / 2)
    assert ly + ORB_D / 2 == pytest.approx(work[1] + work[3] - HOME_GAP)
    assert box_inside((lx - ORB_D / 2, ly - ORB_D / 2, ORB_D, ORB_D), work)


def test_the_orb_rests_on_the_display_the_user_is_on(rig):
    rig.settle()
    assert (rig.orb.x, rig.orb.y) == HOME_PRIMARY
    assert rig.overlay.home_monitor() is PRIMARY
    rig.pointer = [-900.0, 500.0]  # the user moves to the left display
    rig.bridge.liveState.emit("connecting", "")
    rig.settle()
    assert rig.overlay.home_monitor() is LEFT
    assert (rig.orb.x, rig.orb.y) == home_point(LEFT), "it flew home to the left display"


# --------------------------------------------------------------------------- motion maths


@pytest.mark.parametrize("ease", [ease_flight, ease_out_cubic, ease_in_out_cubic, ease_out, cubic_bezier(0.2, 0.0, 0.0, 1.0)])
def test_easing_runs_from_zero_to_one_without_overshoot(ease):
    assert ease(0.0) == 0.0 and ease(1.0) == 1.0
    assert ease(-1.0) == 0.0 and ease(2.0) == 1.0
    last = 0.0
    for i in range(1, 201):
        v = ease(i / 200)
        assert 0.0 <= v <= 1.0, "never bouncy"
        assert v >= last - 1e-6, "monotonic"
        last = v


def test_the_one_curve_matches_the_theme():
    from voxling.ui.overlay_geometry import EASE_OUT

    assert EASE_OUT == theme.EASE_OUT


def test_flight_duration_scales_a_little_and_is_capped():
    base = theme.DUR_FLIGHT
    assert flight_duration(0.5, base) == 0.0
    assert flight_duration(600, base) == pytest.approx(base)
    assert flight_duration(50, base) < flight_duration(600, base) < flight_duration(1500, base)
    assert flight_duration(100_000, base) == pytest.approx(base * 1.6)


def test_flight_starts_and_lands_exactly_and_bows_gently():
    f = Flight.plan((100.0, 900.0), (1700.0, 300.0), now=0.0, base_ms=theme.DUR_FLIGHT)
    assert f.pos(0.0) == (100.0, 900.0)
    assert f.pos(f.dur) == (1700.0, 300.0)
    dist = math.hypot(1600, 600)
    worst = max(abs((1700 - 100) * (900 - y) - (100 - x) * (300 - 900)) / dist for x, y in (f.point(i / 100) for i in range(101)))
    assert 10 < worst <= 60.0 + 1e-6


def test_flight_bows_up_and_flips_to_stay_inside():
    cx, cy = flight_control((0.0, 500.0), (1000.0, 500.0))
    assert cy < 500 and cx == 500
    cx, cy = flight_control((0.0, 5.0), (1000.0, 5.0), keep_inside=(0, 0, 2000, 1000))
    assert cy > 5


def test_tween_reaches_its_target_and_reports_activity():
    t = Tween(0.0)
    assert not t.active(0.0)
    t.to(1.0, now=100.0, dur=200.0)
    assert t.active(150.0) and 0.0 < t.value(150.0) < 1.0
    assert t.value(300.0) == 1.0 and not t.active(300.0)
    t.to(0.0, now=300.0, dur=0.0)
    assert t.value(300.0) == 0.0


# --------------------------------------------------------------------------- placement


def test_place_box_prefers_east_and_stays_clear_of_the_anchor():
    bounds = (0.0, 0.0, 1000.0, 600.0)
    box, side = place_box((500.0, 300.0), (120.0, 28.0), bounds, gap=19.0)
    assert side == "e" and box == (519.0, 286.0, 120.0, 28.0)
    box, side = place_box((960.0, 300.0), (120.0, 28.0), bounds, gap=19.0)
    assert side == "w" and box[0] + box[2] == 941.0


@pytest.mark.parametrize("size", [(60.0, 26.0), (260.0, 48.0), (320.0, 180.0)])
def test_place_box_always_stays_inside_the_screen(size):
    bounds = (0.0, 0.0, 1024.0, 640.0)
    area = inset(bounds, 8.0)
    for ax in range(0, 1025, 64):
        for ay in range(0, 641, 40):
            box, side = place_box((float(ax), float(ay)), size, bounds, gap=20.0, along=0.1)
            assert box_inside(box, area), (ax, ay, box)
            if side:
                assert not box_contains(box, ax, ay, 19.9)


def test_pill_never_covers_its_target():
    size = (420.0, 62.0)
    for bounds in ((0.0, 0.0, 2048.0, 1112.0), (0.0, 0.0, 1280.0, 680.0), (0.0, 0.0, 800.0, 560.0)):
        area = inset(bounds, PILL_MARGIN)
        for tx in range(0, int(bounds[2]) + 1, 40):
            for ty in range(0, int(bounds[3]) + 1, 20):
                box = place_pill((float(tx), float(ty)), size, bounds, margin=PILL_MARGIN)
                assert box_inside(box, area), (bounds, tx, ty, box)
                assert not box_contains(box, tx, ty, 13.9), (bounds, tx, ty, box)


def test_pill_without_a_target_sits_above_the_resting_orb(rig):
    rig.settle()
    rig.bridge.confirmRequested.emit({"id": "c-2", "kind": "drive", "title": "Needs the pointer", "timeout_s": 30,
                                      "x": None, "y": None})
    mon, box = rig.overlay.pill_placement()
    assert mon is PRIMARY
    assert box[0] + box[2] / 2 == pytest.approx(1024.0, abs=1.0)
    ox, oy = PRIMARY.to_local(*HOME_PRIMARY)
    assert box[1] + box[3] < oy - ORB_D / 2, "above the orb, never over it"


def test_pill_appears_near_its_target_on_the_negative_x_display(rig):
    rig.bridge.confirmRequested.emit(
        {"id": "c-1", "kind": "risk", "title": 'Click "Send"', "detail": "This sends a message.", "timeout_s": 30,
         "x": -768, "y": 324}
    )
    mon, box = rig.overlay.pill_placement()
    assert mon is LEFT
    tx, ty = LEFT.to_local(-768, 324)
    assert not box_contains(box, tx, ty, 13.9)
    assert box_inside(box, inset(LEFT.work_bounds(), PILL_MARGIN - 1))
    # The action label steps aside for a pill about the same target.
    rig.bridge.companionState.emit("working", "")
    rig.bridge.pointerTarget.emit(-768, 324, 'Click "Send"')
    rig.settle(3000)
    assert rig.overlay.label_placement() is None
    rig.bridge.confirmResolved.emit("c-1")
    rig.run(600)
    assert rig.overlay.label_placement() is not None


# --------------------------------------------------------------------------- the state model


def test_every_live_and_task_state_maps_to_a_look():
    for live in LIVE_STATES:
        for task in COMPANION_STATES:
            assert resolve_state(live, task) in VISUAL_STATES
    assert set(LOOKS) == set(VISUAL_STATES)
    expect = {
        ("off", "idle"): "idle",
        ("connecting", "idle"): "connecting",
        ("listening", "idle"): "listening",
        ("hearing", "idle"): "hearing",
        ("thinking", "idle"): "thinking",
        ("speaking", "idle"): "speaking",
        ("acting", "idle"): "acting",
        ("reconnecting", "idle"): "reconnecting",
        ("error", "idle"): "error",
        ("off", "listening"): "hearing",  # hold-to-talk: the microphone is open
        ("off", "thinking"): "thinking",
        ("off", "working"): "acting",
        ("listening", "working"): "acting",
        ("speaking", "working"): "speaking",  # what it says aloud wins over what it does
        ("off", "paused"): "paused",
        ("speaking", "paused"): "paused",  # waiting for the user wins over everything
        ("off", "error"): "error",
        ("listening", "done"): "done",
        ("reconnecting", "done"): "reconnecting",
        ("error", "paused"): "paused",
    }
    for (live, task), want in expect.items():
        assert resolve_state(live, task) == want, (live, task)


def test_each_state_differs_by_shape_or_motion_not_only_colour():
    def shape(name):
        k = LOOKS[name]
        return (
            k.diameter, k.spin > 0.2, k.gather > 0, k.breath > 0, k.ripple > 0, k.glow_spk > 0, k.pulse > 0,
            k.arc > 0, k.band > 0, k.band_wave > 0, k.motes > 0, k.core > 0, k.hollow > 0,
        )

    shapes = {name: shape(name) for name in VISUAL_STATES}
    # Colour-only pairs are allowed only where a sign or the ring tells them apart.
    signed = {"paused", "error", "done", "acting"}
    for a in VISUAL_STATES:
        for b in VISUAL_STATES:
            if a < b and shapes[a] == shapes[b]:
                assert a in signed or b in signed, (a, b)
    assert LOOKS["idle"].diameter == IDLE_D == 40.0 and LOOKS["listening"].diameter == ORB_D == 56.0
    assert LOOKS["thinking"].ripple == 0 and LOOKS["speaking"].ripple == 0, "the outline is still while thinking and speaking"
    assert LOOKS["hearing"].glow_spk == 0, "hearing never pulses like speaking"
    assert frame_interval("idle") is None and frame_interval("paused") is None and frame_interval("error") is None


# --------------------------------------------------------------------------- still cues

# How to bring the overlay into each state (live state, task state), as the demo does.
DRIVE = {
    "idle": ("off", "idle"), "connecting": ("connecting", "idle"), "listening": ("listening", "idle"),
    "hearing": ("hearing", "idle"), "thinking": ("thinking", "idle"), "speaking": ("speaking", "idle"),
    "acting": ("acting", "working"), "reconnecting": ("reconnecting", "idle"), "error": ("error", "idle"),
    "paused": ("listening", "paused"), "done": ("listening", "done"),
}
LIVE_LOOK_STATES = ("idle", "connecting", "listening", "hearing", "thinking", "speaking", "acting", "reconnecting")
CUES = ("arc", "arc_gap", "band", "band_wave", "motes", "core", "hollow")


def _settled_frame(qapp, state: str, animations: bool):
    r = Rig(monitors=[PRIMARY], animations=animations)
    try:
        live, task = DRIVE[state]
        r.settle()
        r.bridge.liveState.emit(live, "")
        r.bridge.companionState.emit(task, "")
        r.run(theme.DUR_ORB + 120)  # well inside done's linger
        assert r.orb.state == state
        return r.frame()
    finally:
        r.close()


def _paint_frame(f, radius: float, dark: bool, bg: tuple[int, int, int], dpr: float = 1.25):
    """Paint one orb frame (the drop at ``radius`` DIPs, frosted) alone on ``bg``; its pixels as an array."""
    import numpy as np

    from voxling.ui.overlay_paint import paint_orb

    half = radius * 2.0
    size = int(round(2 * half * dpr))
    mon = Monitor("CELL", 0, 0, size, size, dpr)
    f = f._replace(x=half * dpr, y=half * dpr, radius=radius, opacity=1.0)
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(QColor(*bg))
    p = QPainter(img)
    paint_orb(p, f, mon, dark=dark)
    p.end()
    a = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(size, img.bytesPerLine() // 4, 4)[:, :size, :3]
    return a[..., ::-1].astype(float)  # BGRA in memory -> RGB


def _disc(rgb, radius: float, dpr: float = 1.25):
    import numpy as np

    n = rgb.shape[0]
    yy, xx = np.mgrid[0:n, 0:n]
    return (xx - n / 2 + 0.5) ** 2 + (yy - n / 2 + 0.5) ** 2 <= (radius * dpr) ** 2


def test_every_live_state_carries_its_still_cue_with_motion_on_and_off(qapp):
    """The mark a state paints is the same whether the orb moves or not."""
    expect = {
        "idle": set(), "connecting": {"arc"}, "listening": {"band"}, "hearing": {"band", "band_wave"},
        "thinking": {"motes"}, "speaking": {"core"}, "acting": {"hollow"}, "reconnecting": {"arc", "arc_gap"},
        "error": set(), "paused": set(), "done": set(),
    }
    for state in VISUAL_STATES:
        still = _settled_frame(qapp, state, animations=False)
        moving = _settled_frame(qapp, state, animations=True)
        for cue in CUES:
            assert getattr(still, cue) == getattr(moving, cue) == getattr(LOOKS[state], cue), (state, cue)
        assert {c for c in CUES if getattr(still, c) > 0} == expect[state], state
        assert still.sign == moving.sign


def test_every_pair_of_states_differs_in_a_still_without_colour(qapp):
    """With motion off (and so in any one frame), each state is told apart by
    shape alone. Every state's motion-off frame is repainted with the same
    colours, brightness and size as listening; what is left (arc, ring, wave,
    points of light, core, hole, sign, swirl) must still differ between every
    pair, at 40 and 56 px, light and dark glass, over white and over a dark app.
    Connecting and reconnecting share the arc; reconnecting's is broken in the
    middle, because orange and amber alone are neighbours. They differ by hue too.

    Without the cues the live states are identical here (0.0 apart); with them
    the closest pair is 3.7 levels of luminance apart on average over the drop."""
    import numpy as np

    neutral = LOOKS["listening"]
    frames = {s: _settled_frame(qapp, s, animations=False) for s in VISUAL_STATES}
    for diameter in (40.0, 56.0):
        radius = diameter / 2.0
        for dark in (False, True):
            for bg in ((255, 255, 255), (24, 26, 32)):
                rgb = {s: _paint_frame(f, radius, dark, bg) for s, f in frames.items()}
                grey = {
                    s: _paint_frame(f._replace(c0=neutral.c0, c1=neutral.c1, c2=neutral.c2, energy=neutral.energy,
                                               bloom=neutral.bloom), radius, dark, bg)
                    for s, f in frames.items()
                }
                mask = _disc(rgb["idle"], radius)
                lum = {s: (0.2126 * v[..., 0] + 0.7152 * v[..., 1] + 0.0722 * v[..., 2])[mask] for s, v in grey.items()}
                for i, a in enumerate(VISUAL_STATES):
                    for b in VISUAL_STATES[i + 1:]:
                        if {a, b} == {"connecting", "reconnecting"}:
                            hue = np.abs(rgb[a][mask].mean(axis=0) - rgb[b][mask].mean(axis=0)).sum()
                            assert hue > 30.0, (a, b, diameter, dark, bg, hue)
                        d = float(np.abs(lum[a] - lum[b]).mean())
                        assert d > 2.0, (a, b, diameter, dark, bg, round(d, 2))


def test_idle_is_unmistakably_quieter(qapp):
    """Idle is the small, dim bead: smaller than every live state and its colour the faintest."""
    import numpy as np

    idle = LOOKS["idle"]
    for state in LIVE_LOOK_STATES[1:]:
        assert idle.diameter <= LOOKS[state].diameter - 6.0 and idle.energy <= LOOKS[state].energy - 0.3, state
    frames = {s: _settled_frame(qapp, s, animations=False) for s in ("idle", "listening", "connecting")}
    for dark in (False, True):
        rgb = {s: _paint_frame(f, 20.0, dark, (128, 128, 128)) for s, f in frames.items()}
        mask = _disc(rgb["idle"], 20.0)

        def chroma(v):
            px = v[mask]
            return float((px.max(axis=1) - px.min(axis=1)).mean())

        assert chroma(rgb["idle"]) < 0.8 * min(chroma(rgb["listening"]), chroma(rgb["connecting"])), dark


def test_paint_orb_still_paints_every_state_at_any_size(qapp):
    import numpy as np

    from voxling.ui.overlay_model import still_frame
    from voxling.ui.overlay_paint import paint_orb_still

    def render(state, radius, dark, center=None, dpr=1.0):
        n = int(radius * 4)
        img = QImage(int(n * dpr), int(n * dpr), QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(0)
        p = QPainter(img)
        extent = paint_orb_still(p, center if center is not None else QPointF(n / 2, n / 2), radius, state, dark=dark, dpr=dpr)
        p.end()
        a = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)
        return a[:, : img.width()].astype(float), extent

    seen = {}
    for state in VISUAL_STATES:
        for radius in (12.0, 20.0, 28.0, 48.0):
            for dark in (False, True):
                px, extent = render(state, radius, dark)
                alpha = px[..., 3]
                assert alpha.max() == 255, (state, radius, dark, "the drop is opaque somewhere")
                n = alpha.shape[0]
                c = n // 2
                ring = alpha[c, int(c + radius * 0.85)]
                assert ring > 200, (state, radius, "it paints at the radius asked for")
                ys, xs = np.nonzero(alpha > 8)
                assert abs((xs.min() + xs.max()) / 2 - c) <= radius * 0.12 + 1, (state, radius, "centred")
                assert radius < extent < radius * 2.0 + 8, (state, extent)
        seen[state] = render(state, 28.0, False)[0]
        f = still_frame(state, 0, 0, 28.0)
        assert f.opacity == 1.0 and f.ring == 0.0 and f.ripple == 0.0 and f.stretch == 1.0 and f.shake == 0.0
        assert f.sign_t in (0.0, 1.0) and (f.sign != "") == (state in ("paused", "error", "done"))
    # Acting's hole lets the background through at the centre.
    assert seen["acting"][56, 56, 3] < 60 and seen["listening"][56, 56, 3] > 200
    # A tuple centre at 200 % lands where the QPointF does, and an unknown state paints as idle.
    a, _ = render("listening", 20.0, False, center=(40.0, 40.0), dpr=2.0)
    b, _ = render("listening", 20.0, False, center=QPointF(40.0, 40.0), dpr=2.0)
    assert np.array_equal(a, b) and a.shape[0] == 160
    unknown, _ = render("dancing", 20.0, False)
    idle, _ = render("idle", 20.0, False)
    assert np.array_equal(unknown, idle)


def test_the_still_helper_matches_what_a_motion_off_user_sees(qapp):
    from voxling.ui.overlay_model import still_frame

    for state in VISUAL_STATES:
        live = _settled_frame(qapp, state, animations=False)
        still = still_frame(state, live.x, live.y)
        for field in ("radius", "c0", "c1", "c2", "energy", "gather", "bloom", "sign", "sign_t", "ring", "stretch", *CUES):
            assert getattr(still, field) == pytest.approx(getattr(live, field)), (state, field)


def test_acting_opens_its_hole_into_the_ring_without_a_jump(qapp):
    from voxling.ui.overlay_model import still_frame
    from voxling.ui.overlay_paint import HOLLOW_K, orb_path

    f = still_frame("acting", 0.0, 0.0)
    holes = []
    for ring in (0.0, 0.0011, 0.25, 0.5, 0.75, 1.0):
        path, _ = orb_path(f._replace(ring=ring), 0.0, 0.0)
        assert path.fillRule() == Qt.FillRule.OddEvenFill
        assert not path.contains(QPointF(0.0, 0.0)), ring
        # The hole's edge: the furthest point from the centre still outside the glass.
        r = 0.0
        while not path.contains(QPointF(r + 0.1, 0.0)):
            r += 0.1
        holes.append(r)
    assert holes[0] == pytest.approx(HOLLOW_K * f.radius, abs=0.2)
    assert all(b >= a - 0.2 for a, b in zip(holes, holes[1:])), holes
    assert max(b - a for a, b in zip(holes, holes[1:])) < 3.0, holes
    flying = f._replace(stretch=1.4, angle=0.3)
    path, _ = orb_path(flying, 0.0, 0.0)
    assert not path.contains(QPointF(0.0, 0.0)), "the hole travels with the capsule"


def test_unknown_states_are_ignored(rig):
    assert not rig.orb.set_live("dancing", "", 0.0)
    assert not rig.orb.set_task("dancing", "", 0.0)
    rig.bridge.liveState.emit("dancing", "")
    rig.bridge.companionState.emit("dancing", "")
    assert rig.orb.state == "idle"


def test_states_morph_and_never_cut(rig):
    rig.settle()
    assert rig.frame().radius == pytest.approx(IDLE_D / 2)
    rig.bridge.liveState.emit("listening", "")
    rig.run(theme.DUR_ORB * 0.2)
    mid = rig.frame()
    assert IDLE_D / 2 < mid.radius < ORB_D / 2 * 1.03, "half way between the bead and the orb"
    c_idle, c_listen = LOOKS["idle"].c1, LOOKS["listening"].c1
    if c_idle != c_listen:
        assert mid.c1 != c_listen
    rig.run(theme.DUR_ORB)
    assert rig.frame().radius == pytest.approx(ORB_D / 2, rel=0.03)


def test_rest_is_a_small_bead_with_no_timer_and_no_repaint(rig):
    rig.settle()
    f = rig.frame()
    assert rig.orb.state == "idle" and f.radius == pytest.approx(IDLE_D / 2) and f.opacity == 1.0
    assert not rig.overlay.timer_active
    frames = rig.overlay.frames
    rig.clock.t += 5000
    QTest.qWait(30)
    assert rig.overlay.frames == frames, "nothing ticks at rest"
    rig.overlay.tick()
    assert rig.overlay.dirty_log == {}, "and an extra step repaints nothing"


def test_listening_breathes_slowly_at_a_low_frame_rate(rig):
    rig.bridge.liveState.emit("listening", "")
    rig.run(theme.DUR_ORB + 100)
    assert rig.overlay.timer_active and rig.overlay._timer.interval() >= 30, "about 30 frames a second, not 60"
    radii = []
    for _ in range(40):
        rig.run(100)
        radii.append(rig.frame().radius)
    spread = (max(radii) - min(radii)) / (ORB_D / 2)
    assert 0.03 <= spread <= 0.065, "a 2 to 3 % breath"
    assert rig.frame().ripple == 0.0


def test_hearing_follows_the_voice_quickly_and_lets_go_slowly(rig):
    rig.bridge.liveState.emit("hearing", "")
    rig.run(theme.DUR_ORB + 50, mic=0.0)
    assert rig.frame().ripple == 0.0
    assert rig.overlay._timer.interval() <= 17, "level-driven: every frame"
    rest = rig.frame().radius
    rig.run(60, step=16, mic=1.0)
    assert rig.orb.mic.value >= 0.8, "within about 60 ms of the level"
    f = rig.frame()
    assert f.ripple > 0.06 and f.radius > rest * 1.08, "the rim ripples and the drop swells"
    rig.run(60, step=16, mic=0.0)
    assert rig.orb.mic.value > 0.5, "the release is slower than the attack"
    rig.run(2000, step=16, mic=0.0)
    assert rig.orb.mic.value == 0.0 and rig.frame().ripple == 0.0


def test_speaking_pulses_light_and_keeps_the_outline_still(rig):
    rig.bridge.liveState.emit("speaking", "")
    rig.run(theme.DUR_ORB + 50, spk=0.0)
    dim = rig.frame()
    rig.run(200, step=16, spk=0.9, mic=0.0)
    lit = rig.frame()
    assert lit.light > dim.light + 0.5 and lit.radius > dim.radius
    assert lit.ripple == 0.0 and lit.stretch == 1.0, "speaking never ripples like hearing"
    rig.run(200, step=16, mic=0.9, spk=0.0)
    assert rig.frame().ripple == 0.0, "the user's voice does not ripple a speaking orb"


def test_thinking_gathers_its_light_with_a_still_outline(rig):
    rig.bridge.liveState.emit("thinking", "")
    rig.run(theme.DUR_ORB + 100, mic=0.8)
    f = rig.frame()
    assert f.gather == pytest.approx(1.0) and f.ripple == 0.0 and f.stretch == 1.0
    spin = f.spin
    rig.run(500)
    assert rig.frame().spin != spin, "and it circulates"


def test_acting_stretches_in_flight_lands_as_a_ring_and_comes_home(rig):
    o = rig.orb
    rig.bridge.liveState.emit("acting", "")
    rig.bridge.companionState.emit("working", "")
    rig.settle(1500)
    rig.bridge.pointerTarget.emit(400, 300, 'Click "Send"')
    assert o.in_flight
    stretched = 0.0
    while o.in_flight:
        rig.run(8)
        stretched = max(stretched, rig.frame().stretch)
    assert stretched > 1.25, "a short capsule along its path"
    assert (o.x, o.y) == (400.0, 300.0), "the centre marks the exact pixel"
    rig.settle()
    f = rig.frame()
    assert f.ring == 1.0 and f.stretch == 1.0
    assert rig.overlay.label_placement() is not None and o.label_text() == 'Click "Send"'
    assert not rig.overlay.timer_active or rig.overlay._timer.interval() >= 30
    rig.bridge.pointerRelease.emit()
    rig.run(30)
    assert o.in_flight and o.pin is None
    rig.settle()
    assert (o.x, o.y) == HOME_PRIMARY and rig.frame().ring == 0.0


def test_flight_hands_over_to_the_negative_x_display(rig):
    o = rig.orb
    rig.bridge.companionState.emit("working", "")
    rig.settle(1500)
    rig.bridge.pointerTarget.emit(-900, 400, "there")
    seen = set()
    while o.in_flight:
        rig.run(8)
        seen.add(rig.overlay.screens.monitor_at(o.x, o.y).name)
    assert seen == {PRIMARY.name, LEFT.name}
    assert (o.x, o.y) == (-900.0, 400.0)
    rig.settle()
    assert rig.overlay.label_placement()[0] == LEFT.key


def test_error_shakes_once_then_is_still_and_says_why(rig):
    rig.bridge.liveState.emit("error", "Could not reach Google")
    rig.run(SHAKE_MS / 4)
    assert rig.frame().shake != 0.0 and abs(rig.frame().shake) <= 5.0
    rig.run(SHAKE_MS + theme.DUR_ORB)
    rig.settle()
    assert rig.frame().shake == 0.0 and not rig.overlay.timer_active, "then still"
    assert rig.frame().sign == "error"
    assert rig.orb.label_text() == "Could not reach Google" and rig.overlay.label_placement() is not None


def test_reconnecting_pulses_slowly_and_paused_is_still(rig):
    rig.bridge.liveState.emit("reconnecting", "Reconnecting")
    rig.run(theme.DUR_ORB + 50)
    assert rig.overlay.timer_active and rig.overlay._timer.interval() >= 45
    energies = []
    for _ in range(30):
        rig.run(100)
        energies.append(rig.frame().energy)
    assert max(energies) - min(energies) > 0.3
    rig.bridge.liveState.emit("listening", "")
    rig.bridge.companionState.emit("paused", "Waiting for you")
    rig.settle()
    assert not rig.overlay.timer_active and rig.frame().sign == "pause"


def test_done_washes_green_then_returns_to_listening(rig):
    rig.bridge.liveState.emit("listening", "")
    rig.bridge.companionState.emit("working", "")
    rig.run(300)
    rig.bridge.companionState.emit("done", "")
    rig.run(theme.DUR_ORB + 50)
    assert rig.orb.state == "done" and rig.frame().c0 == LOOKS["done"].c0
    rig.run(DONE_LINGER_MS)
    assert rig.orb.state == "listening", "the wash fades back to listening"
    rig.run(theme.DUR_ORB + 50)
    assert rig.frame().c0 == LOOKS["listening"].c0


def test_companion_disabled_hides_the_orb_but_not_ink_or_pill(qapp):
    settings = Settings()
    settings.companion_enabled = False
    r = Rig(settings=settings)
    try:
        r.settle()
        assert not r.orb.visible(r.clock.t) and r.overlay.orb_frame() is None
        r.bridge.liveState.emit("hearing", "")
        r.bridge.caption.emit("voxling", "hello", False)
        r.settle(2000)
        assert r.overlay.orb_frame() is None and r.overlay.caption_placement("voxling") is None
        r.bridge.inkDraw.emit("circle", [500, 500, 40], 0)
        r.bridge.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "Send", "timeout_s": 30, "x": 500, "y": 500})
        r.run(400)
        assert r.overlay.ink.items and r.overlay.pill.active
    finally:
        r.close()


# --------------------------------------------------------------------------- levels


def test_level_follower_attack_release_and_bounds():
    f = LevelFollower(attack_ms=28.0, release_ms=220.0)
    assert f.push(1.0)
    f.step(28.0)
    assert f.value == pytest.approx(1 - math.exp(-1), abs=0.01), "one attack constant gets 63 % of the way"
    for _ in range(10):
        f.step(16.0)
    assert f.value == 1.0 and f.settled
    f.push(0.0)
    f.step(28.0)
    assert f.value > 0.8, "letting go is slower"
    for _ in range(100):
        f.step(16.0)
    assert f.value == 0.0


@pytest.mark.parametrize("bad, target", [(float("nan"), 0.3), ("loud", 0.3), (None, 0.3), (float("inf"), 1.0),
                                         (-5.0, 0.0), (7.0, 1.0), (float("-inf"), 0.0), ("0.5", 0.5)])
def test_level_follower_takes_any_input_and_stays_in_range(bad, target):
    f = LevelFollower()
    f.push(0.3)
    f.push(bad)
    assert f.target == target
    for _ in range(60):
        f.step(16.0)
        assert 0.0 <= f.value <= 1.0
    assert not f.step(0.0) and not f.step(-5.0), "time never runs backwards"


def test_voice_levels_from_the_bridge_are_sanitised(rig):
    rig.bridge.liveState.emit("hearing", "")
    for bad in (float("nan"), float("inf"), -1.0, 12.0):
        rig.bridge.voiceLevel.emit(bad, bad)
        rig.run(50)
        assert 0.0 <= rig.orb.mic.value <= 1.0 and 0.0 <= rig.orb.spk.value <= 1.0
    rig.bridge.micLevel.emit(0.7)  # the hold-to-talk signal feeds the same level
    rig.run(1500)
    assert rig.orb.mic.value == pytest.approx(0.7, abs=0.01)


# --------------------------------------------------------------------------- motion off


def test_motion_off_changes_in_one_step_and_nothing_loops(qapp):
    r = Rig(animations=False)
    try:
        r.settle()
        r.bridge.liveState.emit("listening", "")
        r.overlay.tick()
        assert r.frame().radius == pytest.approx(ORB_D / 2), "the morph happens in one step"
        assert not r.overlay.timer_active, "no breath"
        r.bridge.liveState.emit("hearing", "")
        r.bridge.voiceLevel.emit(0.9, 0.0)
        r.overlay.tick()
        f = r.frame()
        assert f.ripple == 0.0 and f.radius == pytest.approx(ORB_D / 2), "no ripple, no swell"
        assert f.light > 0.5, "the level is shown as brightness"
        assert not r.overlay.timer_active
        r.bridge.liveState.emit("thinking", "")
        r.overlay.tick()
        spin = r.frame().spin
        r.clock.t += 1000
        r.overlay.tick()
        assert r.frame().spin == spin and not r.overlay.timer_active, "nothing circulates"
        r.bridge.liveState.emit("error", "x")
        r.overlay.tick()
        assert r.frame().shake == 0.0 and not r.overlay.timer_active, "no shake"
        r.bridge.companionState.emit("working", "")
        r.bridge.pointerTarget.emit(500, 400, "here")
        r.overlay.tick()
        assert (r.orb.x, r.orb.y) == (500.0, 400.0) and r.frame().ring == 1.0, "it jumps"
        r.bridge.caption.emit("voxling", "hello there", True)
        r.overlay.tick()
        t = r.overlay._texts["voxling"]
        assert t.opacity == 1.0 and t.rise == 0.0
    finally:
        r.close()


# --------------------------------------------------------------------------- captions


def test_caption_model_accumulates_lingers_and_fades():
    m = CaptionModel()
    assert m.update("voxling", "I opened", False, 0.0)
    assert m.update("voxling", "I opened your mail", False, 100.0)
    assert m.line("voxling").text == "I opened your mail" and m.line("voxling").expire is None
    assert m.update("voxling", "I opened your mail.", True, 200.0)
    assert m.line("voxling").expire == 200.0 + CAPTION_LINGER_MS == 2700.0
    m.advance(2600.0)
    assert m.line("voxling").opacity(2600.0) == 1.0
    m.advance(2700.0)
    assert m.line("voxling").fade.target == 0.0, "then it fades"
    m.advance(5000.0)
    assert m.line("voxling").text == ""
    assert not m.update("someone", "x", True, 0.0)
    m.update("you", "  open   my mail ", False, 0.0)
    assert m.line("you").text == "open my mail"


def test_captions_flow_out_of_the_orb_and_never_cover_it(rig):
    rig.bridge.liveState.emit("speaking", "")
    rig.bridge.caption.emit("you", "open my mail", True)
    words = "I opened your mail and started a new message to Sara".split()
    widths = []
    for i in range(1, len(words) + 1):
        rig.bridge.caption.emit("voxling", " ".join(words[:i]), False)
        rig.run(250)
        widths.append(rig.overlay.caption_placement("voxling")[1][2])
    assert widths == sorted(widths) and widths[-1] > widths[0], "it grows with the line"
    key, voxling = rig.overlay.caption_placement("voxling")
    _, you = rig.overlay.caption_placement("you")
    assert key == PRIMARY.key
    ox, oy = PRIMARY.to_local(*HOME_PRIMARY)
    orb = (ox - ORB_D / 2, oy - ORB_D / 2, ORB_D, ORB_D)
    assert not boxes_overlap(voxling, orb) and not boxes_overlap(you, orb)
    assert voxling[1] + voxling[3] < oy - ORB_D / 2, "above the orb"
    assert you[1] + you[3] <= voxling[1], "the user's line sits above Voxling's"
    assert abs(voxling[0] + voxling[2] / 2 - ox) < 1.0, "centred on the orb"
    rig.bridge.caption.emit("voxling", " ".join(words), True)
    rig.run(CAPTION_LINGER_MS - 100)
    assert rig.overlay.caption_placement("voxling") is not None
    rig.run(800)
    assert rig.overlay.caption_placement("voxling") is None, "a final line lingers about 2.5 s, then fades"


def test_long_captions_keep_the_last_two_lines_and_cap_the_width(qapp):
    text = " ".join(f"word{i}" for i in range(120))
    block = layout_tail(text, caption_font(), CAPTION_MAX_W - 36.0, 2)
    assert block.layout.lineCount() == 2 and block.width <= CAPTION_MAX_W - 36.0
    shown = block.layout.text()
    assert shown.startswith("\u2026") and shown.endswith("word119"), "the newest words stay"
    short = layout_tail("Sure.", caption_font(), CAPTION_MAX_W - 36.0, 2)
    assert short.layout.text() == "Sure." and short.layout.lineCount() == 1


def test_right_to_left_captions_lay_out_and_mirror(rig):
    arabic = "فتحت بريدك وبدأت رسالة جديدة إلى سارة. أرفقت تقرير يوم الاثنين وكتبت أن الأرقام نهائية، أخبرني إن أردت تغيير شيء."
    assert is_rtl(arabic) and not is_rtl("Hello عالم")
    rig.bridge.liveState.emit("speaking", "")
    rig.bridge.caption.emit("voxling", " ".join([arabic] * 12), False)
    rig.run(600)
    block = rig.overlay.caption_block("voxling")
    assert block.rtl and block.layout.lineCount() == 2
    assert block.layout.textOption().textDirection() == Qt.LayoutDirection.RightToLeft
    assert block.layout.lineAt(0).naturalTextRect().right() == pytest.approx(block.width, abs=1.5), "lines end at the right"
    _, box = rig.overlay.caption_placement("voxling")
    assert box[2] <= CAPTION_MAX_W + 0.5


@pytest.mark.parametrize("mon", [PRIMARY, LEFT, Monitor("small", -400, -300, 400, 300, 1.0, work=(0.0, 0.0, 400.0, 260.0))],
                         ids=["primary", "left", "small"])
def test_captions_stay_inside_the_work_area(qapp, mon):
    lx, ly = mon.lw / 2, mon.lh / 2
    r = Rig(monitors=[mon], pointer=mon.to_physical(lx, ly))
    try:
        r.bridge.liveState.emit("speaking", "")
        r.bridge.caption.emit("you", "write to Sara and attach the report from Monday please " * 4, True)
        r.bridge.caption.emit("voxling", "I opened your mail and started a new message to Sara. " * 6, False)
        r.bridge.bubble.emit("Your code is 482 913.", 4000)
        r.run(800)
        work = mon.work_bounds()
        for name in ("voxling", "you"):
            key, box = r.overlay.caption_placement(name)
            assert key == mon.key and box_inside(box, work, 0.75), (name, box, work)
            assert box[2] <= CAPTION_MAX_W + 0.5
        key, say = r.overlay.say_placement()
        assert box_inside(say, work, 0.75)
    finally:
        r.close()


def test_live_captions_off_shows_nothing(qapp):
    settings = Settings()
    settings.live_captions = False
    r = Rig(settings=settings)
    try:
        r.bridge.liveState.emit("speaking", "")
        r.bridge.caption.emit("voxling", "hello", True)
        r.bridge.transcript.emit("open my mail", True)
        r.run(300)
        assert r.overlay.caption_placement("voxling") is None and r.overlay.caption_placement("you") is None
    finally:
        r.close()


def test_hold_to_talk_transcript_is_the_users_caption(rig):
    rig.bridge.companionState.emit("listening", "")
    rig.bridge.transcript.emit("open my", False)
    rig.run(300)
    assert rig.overlay.caption_placement("you") is not None and not rig.overlay.captions.line("you").final
    rig.bridge.companionState.emit("thinking", "")
    assert rig.overlay.captions.line("you").final, "listening ended: the line settles"


def test_say_card_stays_until_its_lifetime_ends(rig):
    rig.bridge.liveState.emit("listening", "")
    rig.bridge.bubble.emit("Your code is 482 913.", 3000)
    rig.run(2800)
    assert rig.overlay.say_placement() is not None
    rig.run(800)
    assert rig.overlay.say_placement() is None
    m = BubbleModel()
    m.say("   ", 1000, 0.0)
    assert not m.active


# --------------------------------------------------------------------------- the pill


def _click(pill: ConfirmPill, name: str) -> None:
    centre = pill.button_rect(name).center()
    QTest.mouseClick(pill, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre.toPoint())


def test_pill_buttons_answer_through_the_bridge(rig):
    rig.bridge.confirmRequested.emit({"id": "c-7", "kind": "risk", "title": 'Click "Send"', "detail": "This sends a message.",
                                      "timeout_s": 30, "x": 812, "y": 440})
    pill = rig.overlay.pill
    assert pill is not None and pill.active and pill.request_id == "c-7"
    rig.run(500)
    _click(pill, "primary")
    assert rig.answers == [("c-7", True)]
    _click(pill, "primary")
    assert rig.answers == [("c-7", True)], "one answer per request"
    rig.run(400)
    assert not pill.active and rig.overlay.pill_placement() is None
    rig.bridge.confirmResolved.emit("c-7")
    rig.bridge.confirmRequested.emit({"id": "c-8", "kind": "risk", "title": "Delete 3 files", "timeout_s": 30, "x": 100, "y": 100})
    rig.run(500)
    _click(rig.overlay.pill, "cancel")
    assert rig.answers[-1] == ("c-8", False)


def test_pill_controls_have_hover_pressed_and_keyboard_focus(rig):
    rig.bridge.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "Send", "timeout_s": 30, "x": 300, "y": 300})
    rig.run(500)
    pill = rig.overlay.pill
    assert pill.button_state("primary") == "rest"
    at = pill.button_rect("primary").center()
    QApplication.sendEvent(pill, QMouseEvent(QEvent.Type.MouseMove, at, pill.mapToGlobal(at), Qt.MouseButton.NoButton,
                                             Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    assert pill.button_state("primary") == "hover" and pill.button_state("cancel") == "rest"
    QTest.mousePress(pill, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pill.button_rect("primary").center().toPoint())
    assert pill.button_state("primary") == "pressed"
    QTest.mouseRelease(pill, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pill.button_rect("cancel").center().toPoint())
    assert rig.answers == [], "releasing elsewhere answers nothing"

    def paint() -> QImage:
        img = QImage(pill.width(), pill.height(), QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        pill.paint(p)
        p.end()
        return img

    plain = paint()
    QTest.keyClick(pill, Qt.Key.Key_Tab)
    assert pill.focus_button == "primary"
    focused = paint()
    assert focused != plain, "the focus ring is drawn"
    QTest.keyClick(pill, Qt.Key.Key_Left)
    assert pill.focus_button == "cancel"
    QTest.keyClick(pill, Qt.Key.Key_Return)
    assert rig.answers == [("c-1", False)]
    rig.bridge.confirmRequested.emit({"id": "c-2", "kind": "risk", "title": "Send", "timeout_s": 30, "x": 300, "y": 300})
    rig.run(300)
    QTest.keyClick(rig.overlay.pill, Qt.Key.Key_Escape)
    assert rig.answers[-1] == ("c-2", False), "Esc says not now"


def test_pill_wording_and_replacement(rig):
    assert primary_text("drive") == "Use my mouse" and primary_text("risk") == "Allow"
    rig.bridge.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "One", "timeout_s": 30, "x": 100, "y": 100})
    rig.run(200)
    first_w = rig.overlay.pill.visual_size()[0]
    rig.bridge.confirmRequested.emit({"id": "c-2", "kind": "drive", "title": "This step needs the real pointer",
                                      "detail": "Voxling will move your mouse.", "timeout_s": 30})
    assert rig.overlay.pill.request_id == "c-2" and rig.overlay.pill.visual_size()[0] > first_w
    rig.bridge.confirmResolved.emit("c-1")  # the replaced request's resolve must not hide the new one
    rig.run(400)
    assert rig.overlay.pill.active
    rig.bridge.confirmResolved.emit("c-2")
    rig.run(400)
    assert not rig.overlay.pill.active
    rig.bridge.confirmRequested.emit({"kind": "risk", "title": "No id"})
    assert not rig.overlay.pill.active


def test_pill_counts_down_quietly_and_tidies_up_if_never_resolved(rig):
    rig.settle()
    rig.bridge.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "Send", "timeout_s": 2, "x": 100, "y": 100})
    rig.run(600)
    pill = rig.overlay.pill
    assert pill.remaining_s(rig.clock.t) == pytest.approx(1.4, abs=0.05)
    assert rig.overlay.timer_active and rig.overlay._timer.interval() >= 100, "ten repaints a second, not sixty"
    rig.run(2000, step=50)
    assert pill.remaining_s(rig.clock.t) == 0.0 and pill.active, "the controller owns the timeout"
    rig.run(2500, step=50)
    assert not pill.active and rig.answers == [], "a stale pill goes away without answering"
    rig.settle()
    assert not rig.overlay.timer_active


def test_pill_paints_glass_inside_and_nothing_in_its_margin(rig):
    rig.bridge.confirmRequested.emit({"id": "c-1", "kind": "drive", "title": "Drag the file", "detail": "Needs the pointer.",
                                      "timeout_s": 30, "x": 300, "y": 300})
    rig.run(600)
    pill = rig.overlay.pill
    img = QImage(pill.width(), pill.height(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    pill.paint(p)
    p.end()
    w, h = pill.visual_size()
    assert img.pixelColor(int(PILL_MARGIN + w / 2), int(PILL_MARGIN + h / 2)).alpha() == 255, "the glass is opaque enough to read"
    assert img.pixelColor(1, 1).alpha() == 0, "the margin stays transparent"
    c = pill.button_rect("primary").center()
    allow = img.pixelColor(int(c.x() - pill.button_rect("primary").width() / 2 + 6), int(c.y()))
    assert allow.red() > allow.blue() + 80 and allow.red() > allow.green() + 40, "Allow is the accent orange"


# --------------------------------------------------------------------------- ink


def test_ink_parameters_are_validated():
    assert parse_ink("circle", [1, 2, 3]) == (1.0, 2.0, 3.0)
    assert parse_ink("circle", [1, 2, 0]) is None
    assert parse_ink("arrow", [1, 2, 3]) is None
    assert parse_ink("highlight", [10, 10, -5, 4]) == (5.0, 10.0, 5.0, 4.0)
    assert parse_ink("highlight", [1, 2, 0, 4]) is None
    assert parse_ink("circle", [1, float("nan"), 3]) is None
    assert parse_ink("star", [1, 2, 3]) is None


def test_ink_draws_on_then_rests_then_fades_at_its_lifetime(rig):
    rig.bridge.inkDraw.emit("circle", [500, 500, 40], 1000)
    item = rig.overlay.ink.items[0]
    rig.run(INK_DRAW_MS / 2)
    assert 0.0 < item.progress(rig.clock.t) < 1.0
    rig.run(INK_DRAW_MS)
    rig.run(1000)
    assert item.fade_t0 is not None
    rig.run(INK_FADE_MS + 20)
    assert rig.overlay.ink.items == []
    m = InkModel()
    for i in range(80):
        m.draw("circle", [i, i, 5], 0, 0.0)
    assert len(m.items) == 64


# --------------------------------------------------------------------------- repaint economy


def test_only_the_orbs_rectangle_is_repainted_while_it_moves(rig):
    rig.bridge.liveState.emit("hearing", "")
    rig.run(theme.DUR_ORB + 50, mic=0.3)
    window = PRIMARY.lw * PRIMARY.lh
    for i in range(30):
        rig.clock.t += 17
        rig.bridge.voiceLevel.emit(0.2 + 0.6 * (i % 2), 0.0)
        rig.overlay.tick()
        boxes = rig.overlay.dirty_log.get(PRIMARY.key, [])
        assert boxes, "the orb repaints every frame while hearing"
        assert LEFT.key not in rig.overlay.dirty_log, "the other display repaints nothing"
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
        assert (x1 - x0) * (y1 - y0) < window * 0.01, "never the whole window: about the orb's own rectangle"
        f = rig.frame()
        assert any(box_inside(orb_bounds(f, PRIMARY), b, 0.5) for b in boxes)
        assert orb_outer_radius(f) * 2 < 90.0


def test_every_frame_repaints_old_and_new_place_in_flight(rig):
    rig.bridge.companionState.emit("working", "")
    rig.settle(2000)
    rig.bridge.pointerTarget.emit(1600, 600, "here")
    old = orb_bounds(rig.frame(), PRIMARY)
    rig.clock.t += 17
    rig.overlay.tick()
    boxes = rig.overlay.dirty_log[PRIMARY.key]
    assert any(box_inside(old, b, 0.5) for b in boxes) and any(box_inside(orb_bounds(rig.frame(), PRIMARY), b, 0.5) for b in boxes)


# --------------------------------------------------------------------------- glass and capture


def test_without_capture_everything_is_frosted(rig):
    rig.bridge.liveState.emit("speaking", "")
    rig.bridge.caption.emit("voxling", "hello", False)
    rig.run(600)
    assert not rig.overlay.capture.enabled, "offscreen: no capture exclusion, so no capture"
    assert rig.overlay._clarity_of("orb") == 0.0 and rig.overlay._clarity_of("voxling") == 0.0
    img = QImage(PRIMARY.w, PRIMARY.h, QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(PRIMARY.dpr)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    rig.overlay.paint(p, PRIMARY)
    p.end()
    ox, oy = PRIMARY.to_local(*HOME_PRIMARY)
    assert img.pixelColor(round(ox * PRIMARY.dpr), round(oy * PRIMARY.dpr)).alpha() == 255, "a finished, opaque bead"
    _, box = rig.overlay.caption_placement("voxling")
    assert img.pixelColor(round((box[0] + 4) * PRIMARY.dpr), round((box[1] + box[3] / 2) * PRIMARY.dpr)).alpha() == 255


def test_glass_switched_off_stays_frosted_even_with_a_screen(qapp):
    settings = Settings()
    settings.glass = False
    r = Rig(settings=settings, source=desk_source)
    try:
        r.bridge.liveState.emit("listening", "")
        r.run(600)
        assert not r.overlay.capture.enabled and r.overlay.capture.material("orb") is None
        r.settings.glass = True
        r.bridge.settingsChanged.emit()
        r.run(600)
        assert r.overlay.capture.enabled and r.overlay.capture.material("orb") is not None
        assert r.overlay._clarity_of("orb") == 1.0, "the glass clears once what is behind arrives"
    finally:
        r.close()


def test_every_glass_element_keeps_a_capture_region_and_gives_it_back(qapp):
    r = Rig(source=desk_source)
    try:
        r.settle()
        regions = r.overlay.capture.regions
        assert set(regions) == {"orb"} and regions["orb"].interval_ms == CAPTURE_IDLE_MS, "the resting orb: 2.5 a second"
        assert regions["orb"].box[2] < 200 and regions["orb"].box[3] < 200, "a small region, not the display"
        r.bridge.liveState.emit("speaking", "")
        r.bridge.caption.emit("voxling", "I opened your mail", False)
        r.bridge.caption.emit("you", "open my mail", True)
        r.bridge.bubble.emit("Your code is 482 913.", 0)
        r.bridge.companionState.emit("working", "")
        r.bridge.pointerTarget.emit(600, 400, 'Click "Send"')
        r.run(1200)
        r.bridge.confirmRequested.emit({"id": "c-1", "kind": "drive", "title": "Drag", "timeout_s": 30, "x": None, "y": None})
        r.run(600)
        regions = r.overlay.capture.regions
        assert {"orb", "voxling", "you", "say", "label", "pill"} <= set(regions)
        assert regions["orb"].interval_ms == CAPTURE_ORB_MS, "15 a second while live"
        assert regions["voxling"].interval_ms == CAPTURE_TEXT_MS and regions["pill"].interval_ms == CAPTURE_TEXT_MS
        for name, region in regions.items():
            assert region.box[2] * region.box[3] < 900 * 300 * 1.25 * 1.25, name
            assert r.overlay.capture.material(name) is not None, name
        r.bridge.confirmResolved.emit("c-1")
        r.bridge.pointerRelease.emit()
        r.bridge.companionState.emit("idle", "")
        r.bridge.caption.emit("voxling", "", True)
        r.bridge.caption.emit("you", "", True)
        r.bridge.liveState.emit("off", "")
        r.settle()
        assert set(r.overlay.capture.regions) == {"orb"}, "hidden elements give their regions back"
        assert r.overlay.capture.material("say") is None
    finally:
        r.close()


def test_the_resting_orb_repaints_only_when_what_is_behind_changes(qapp):
    shade = [40]

    def source(box):
        return Image.new("RGB", (box[2], box[3]), (shade[0], 90, 160))

    r = Rig(source=source)
    try:
        r.settle()
        r.run(1000, step=100)
        r.overlay.tick()
        assert r.overlay.dirty_log == {} and not r.overlay.timer_active
        shade[0] = 200
        r.clock.t += CAPTURE_IDLE_MS + 10
        changed = r.overlay.capture.pump(force=False)
        assert changed == ["orb"]
        assert PRIMARY.key in r.overlay.dirty_log, "the new glass was painted"
        r.overlay.capture.pump(force=False)
        r.settle()
        r.overlay.tick()
        assert r.overlay.dirty_log == {}, "and nothing more"
    finally:
        r.close()


# --------------------------------------------------------------------------- real (offscreen) windows


def test_windows_are_click_through_and_quiet_at_rest(offscreen):
    qapp = offscreen
    clock = Clock()
    ctx = AppContext(settings=Settings(), secrets=None, bridge=Bridge())  # type: ignore[arg-type]
    registered: list[int] = []
    ctx.register_window = registered.append
    ov = Overlay(ctx, clock=clock, pointer=lambda: (100.0, 100.0), animations=True)
    ov.start()
    try:
        windows = ov.windows()
        assert len(windows) == len(qapp.screens()) >= 1
        # one window per display, plus the orb's click spot
        assert len(registered) == len(windows) + 1 and all(registered), "every window is registered with the app"
        hit = ov._hit
        assert hit is not None
        hflags = hit.windowFlags()
        assert not (hflags & Qt.WindowType.WindowTransparentForInput), "the click spot takes clicks"
        assert hflags & Qt.WindowType.WindowDoesNotAcceptFocus and hit.focusPolicy() == Qt.FocusPolicy.NoFocus
        for w in windows:
            flags = w.windowFlags()
            assert flags & Qt.WindowType.WindowTransparentForInput
            assert flags & Qt.WindowType.WindowStaysOnTopHint
            assert flags & Qt.WindowType.WindowDoesNotAcceptFocus
            assert (flags & Qt.WindowType.Tool) == Qt.WindowType.Tool
            assert w.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            assert w.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            assert w.focusPolicy() == Qt.FocusPolicy.NoFocus
        for _ in range(80):
            clock.t += 16
            ov.tick()
        assert not ov.timer_active
        assert all(not t.isActive() for t in ov.findChildren(QTimer))
        assert sum(1 for w in windows if w.isVisible()) == 1, "only the display with the resting orb shows a window"
        frames = ov.frames
        QTest.qWait(120)
        assert ov.frames == frames, "no ticks while at rest"

        b = ctx.bridge
        b.liveState.emit("listening", "")
        assert ov.timer_active
        mute = ov.mute_spot
        assert mute is not None and mute.isVisible() and len(registered) == len(windows) + 2, \
            "a conversation brings the mute button's click spot, registered like every window"
        mflags = mute.windowFlags()
        assert not (mflags & Qt.WindowType.WindowTransparentForInput), "the mute spot takes clicks"
        assert mflags & Qt.WindowType.WindowDoesNotAcceptFocus and mute.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert mute.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        b.confirmRequested.emit({"id": "c-1", "kind": "risk", "title": "Send", "timeout_s": 5, "x": 300, "y": 200})
        pill = ov.pill
        assert pill is not None and pill.isVisible() and len(registered) == len(windows) + 3
        flags = pill.windowFlags()
        assert not (flags & Qt.WindowType.WindowTransparentForInput)
        assert flags & Qt.WindowType.WindowDoesNotAcceptFocus and pill.focusPolicy() == Qt.FocusPolicy.NoFocus
        b.confirmResolved.emit("c-1")
        b.liveState.emit("off", "")
        for _ in range(120):
            clock.t += 16
            ov.tick()
        assert not pill.isVisible() and not ov.timer_active
    finally:
        ov.stop()
    assert ov.windows() == [] and ov.pill is None and ov._hit is None and ov.mute_spot is None and not ov.timer_active
    ctx.bridge.liveState.emit("hearing", "after stop")  # disconnected: nothing happens
    assert ov.orb.live == "off" and not ov.timer_active
    ov.stop()  # twice is fine


def test_displays_added_and_removed_at_runtime(offscreen, monkeypatch):
    qapp = offscreen
    clock = Clock()
    ctx = AppContext(settings=Settings(), secrets=None, bridge=Bridge())  # type: ignore[arg-type]
    registered: list[int] = []
    ctx.register_window = registered.append
    ov = Overlay(ctx, clock=clock, pointer=lambda: (100.0, 100.0), animations=True)
    real = qapp.primaryScreen()
    layout = [QtScreenInfo("one", 0, 0, 800, 600, 1.0, (0, 0, 800, 560), True)]
    monkeypatch.setattr(ov, "_read_qt_screens", lambda: (list(layout), [real] * len(layout)))
    monkeypatch.setattr(win32, "enum_monitors", lambda: [])
    ov.start()
    try:
        assert len(ov.windows()) == 1 and len(registered) == 2  # the display's window and the orb's click spot
        first = ov.windows()[0]
        layout.append(QtScreenInfo("two", -1920, 0, 1280, 720, 1.5, (-1920, 0, 1280, 680), False))
        ov._screens_changed()
        assert ov._rebuild_timer.isActive(), "changes are batched"
        ov._rebuild_timer.stop()
        ov._rebuild_screens()
        assert len(ov.windows()) == 2 and ov.windows()[0] is first and len(registered) == 3
        m, lx, ly = ov.screens.locate(-960, 540)
        assert m.dpr == 1.5 and (lx, ly) == (640.0, 360.0)
        layout.pop()
        ov._rebuild_screens()
        assert len(ov.windows()) == 1 and ov.windows()[0] is first
    finally:
        ov.stop()


def test_the_ring_is_centred_on_its_exact_pixel(qapp):
    for dpr in (1.0, 1.25):
        mon = Monitor("m", -400, 100, int(400 * dpr), int(300 * dpr), dpr)
        r = Rig(monitors=[mon], pointer=(-300.0, 150.0))
        try:
            r.bridge.companionState.emit("working", "")
            r.run(300)
            tx, ty = mon.to_physical(200.0, 120.0)
            r.bridge.pointerTarget.emit(int(tx), int(ty), "")
            r.settle()
            img = QImage(mon.w, mon.h, QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            r.overlay.paint(p, mon)
            p.end()
            sx = sy = n = 0.0
            for y in range(img.height()):
                for x in range(img.width()):
                    if img.pixelColor(x, y).alpha() > 250:
                        sx += x + 0.5
                        sy += y + 0.5
                        n += 1
            assert n > 100
            assert sx / n == pytest.approx(int(tx) - mon.x, abs=0.8)
            assert sy / n == pytest.approx(int(ty) - mon.y, abs=0.8)
            assert img.pixelColor(int(tx) - mon.x, int(ty) - mon.y).alpha() < 128, "the target shows through the ring"
            assert img.pixelColor(2, 2).alpha() == 0, "everything else stays transparent"
        finally:
            r.close()


def test_text_wraps_and_is_cut_with_an_ellipsis(qapp):
    block = layout_text("word " * 200, caption_font(), 294.0, 4)
    assert block.layout.lineCount() == 4 and block.width <= 294.0
    assert block.layout.text().endswith("\u2026")


def test_bridge_model_names_cover_the_whole_vocabulary():
    o = OrbModel()
    for s in LIVE_STATES:
        assert o.set_live(s, "", 0.0)
    for s in COMPANION_STATES:
        assert o.set_task(s, "", 0.0)


def test_the_resting_orb_takes_a_click(offscreen):
    """Left click on the resting orb starts or ends a conversation; right click opens the panel."""
    from PySide6.QtCore import QPoint

    clock = Clock()
    ctx = AppContext(settings=Settings(), secrets=None, bridge=Bridge())  # type: ignore[arg-type]
    ctx.register_window = lambda hwnd: None
    toggles: list[int] = []
    panels: list[int] = []
    ctx.bridge.liveToggleRequested.connect(lambda: toggles.append(1))
    ctx.bridge.showPanelRequested.connect(lambda: panels.append(1))
    ov = Overlay(ctx, clock=clock, pointer=lambda: (100.0, 100.0), animations=True)
    ov.start()
    try:
        for _ in range(80):
            clock.t += 16
            ov.tick()
        hit = ov._hit
        assert hit is not None and hit.isVisible(), "shown over the orb while it rests"
        centre = QPoint(hit.width() // 2, hit.height() // 2)
        QTest.mouseClick(hit, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
        QTest.mouseClick(hit, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, centre)
        QTest.mouseClick(hit, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(1, 1))  # a corner: off the disc
        assert toggles == [1] and panels == [1]

        ctx.settings.companion_enabled = False
        ctx.bridge.settingsChanged.emit()
        for _ in range(80):
            clock.t += 16
            ov.tick()
        assert not hit.isVisible(), "no orb, nothing to click"
    finally:
        ov.stop()


# --------------------------------------------------------------------------- the mute button beside the orb


def _orb_local(rig, mon=PRIMARY):
    hx, hy = rig.orb.home
    return mon.to_local(hx, hy)


def _talk(rig, state: str = "listening", ms: float = 700.0) -> None:
    rig.bridge.liveState.emit(state, "")
    rig.run(ms)


def test_mute_button_shows_only_during_a_conversation_with_the_setting_on(rig):
    rig.settle()
    assert not rig.overlay.mute_shown() and rig.overlay.mute_placement() is None, "no conversation, no button"
    _talk(rig)
    place = rig.overlay.mute_placement()
    assert place is not None and place[0] == PRIMARY.key
    x, y, w, h = place[1]
    assert (w, h) == (32.0, 32.0)
    ox, oy = _orb_local(rig)
    assert y + h / 2 == pytest.approx(oy, abs=0.8), "centred on the orb's height"
    widest = ORB_D / 2 * 1.2  # the orb at full voice
    assert x + w <= ox - widest - 8, "beside the orb, on the leading side (left), never over it"
    assert box_inside(place[1], PRIMARY.work_bounds()), "inside the work area"
    for state in ("hearing", "thinking", "speaking", "connecting", "reconnecting"):
        _talk(rig, state, 300)
        assert rig.overlay.mute_shown(), state
    _talk(rig, "error", 400)
    assert not rig.overlay.mute_shown(), "a conversation that failed has nothing to mute"
    _talk(rig, "listening")
    rig.settings.live_mute_button = False
    rig.bridge.settingsChanged.emit()
    rig.run(400)
    assert not rig.overlay.mute_shown() and rig.overlay.mute_placement() is None, "the setting hides it"
    rig.settings.live_mute_button = True
    rig.bridge.settingsChanged.emit()
    rig.run(400)
    assert rig.overlay.mute_shown()
    _talk(rig, "off", 600)
    assert not rig.overlay.mute_shown(), "it goes when the conversation ends"
    rig.settle()
    assert rig.overlay._mute_place is None and "mute" not in rig.overlay.capture.regions


def test_mute_button_is_glass_and_repaints_only_its_own_rectangle(qapp):
    from voxling.ui.overlay import MUTE_SHADOW_PAD
    from voxling.ui.overlay_geometry import grow

    r = Rig(source=desk_source)
    try:
        _talk(r)
        r.settle()
        assert "mute" in r.overlay.capture.regions, "its glass sees what is behind it, like every glass element"
        box = r.overlay.mute_placement()[1]
        r.overlay._mute_hovered(True)
        r.clock.t += 16
        r.overlay.tick()
        dirty = r.overlay.dirty_log.get(PRIMARY.key, [])
        assert grow(box, MUTE_SHADOW_PAD) in dirty, "hover repaints the button"
        assert all(b[2] * b[3] <= 260 * 260 for b in dirty), "and nothing large"
        r.run(theme.DUR_STATE + 40)
        assert r.overlay._mute_hover.value(r.clock.t) == 1.0
    finally:
        r.close()


def test_mute_button_on_the_leading_side_right_to_left(qapp):
    from voxling.ui import i18n

    i18n.set_language("ar")
    r = Rig()
    try:
        _talk(r)
        x, y, w, h = r.overlay.mute_placement()[1]
        ox, oy = _orb_local(r)
        assert x >= ox + ORB_D / 2 * 1.2 + 8, "right to left the button leads on the right"
        assert y + h / 2 == pytest.approx(oy, abs=0.8)
    finally:
        r.close()
        i18n.set_language("en")


def test_mute_button_follows_the_orb_to_the_other_display(qapp):
    r = Rig(pointer=(-900.0, 500.0))  # on the 100 % display to the left
    try:
        _talk(r)
        place = r.overlay.mute_placement()
        assert place is not None and place[0] == LEFT.key
        x, y, w, h = place[1]
        ox, oy = _orb_local(r, LEFT)
        assert x + w < ox - ORB_D / 2 and box_inside(place[1], LEFT.work_bounds())
        assert x == round(x) and y == round(y), "on whole pixels at 100 %"
        r.pointer = [1280.0, 700.0]  # the user moves to the 125 % display
        r.overlay._on_foreground()
        r.run(1500)
        place = r.overlay.mute_placement()
        assert place is not None and place[0] == PRIMARY.key
        x, y, _w, _h = place[1]
        assert round(x * 1.25, 6) == round(x * 1.25) and round(y * 1.25, 6) == round(y * 1.25), "on whole device pixels at 125 %"
    finally:
        r.close()


def test_mute_button_hides_while_the_orb_leaves_home_to_act(rig):
    _talk(rig)
    assert rig.overlay.mute_shown()
    rig.bridge.liveState.emit("acting", "")
    rig.bridge.companionState.emit("working", "")
    rig.run(100)
    rig.bridge.pointerTarget.emit(900, 400, 'Click "Send"')
    rig.run(60)
    assert not rig.overlay.mute_shown(), "hidden the moment the orb leaves"
    rig.run(1500)
    assert not rig.overlay.mute_shown(), "and while it sits on the target"
    rig.bridge.pointerRelease.emit()
    rig.bridge.companionState.emit("idle", "")
    rig.bridge.liveState.emit("listening", "")
    rig.settle()
    assert rig.overlay.mute_shown(), "back home, back beside it"


def test_clicking_the_mute_button_asks_the_controller(rig):
    asked: list[int] = []
    rig.bridge.muteToggleRequested.connect(lambda: asked.append(1))
    rig.overlay._mute_clicked()
    assert asked == [], "nothing to click outside a conversation"
    _talk(rig)
    rig.overlay._mute_clicked()
    assert asked == [1]
    assert not rig.orb.muted, "the look waits for the controller's answer (liveMuted)"


def test_live_muted_changes_the_look_and_clears_when_the_conversation_ends(rig):
    _talk(rig)
    rig.settle()

    def shot():
        img = QImage(PRIMARY.w, PRIMARY.h, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(PRIMARY.dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        rig.overlay.paint(p, PRIMARY)
        p.end()
        return img

    def crop(img, box):
        x, y, w, h = box
        d = PRIMARY.dpr
        return img.copy(int(x * d), int(y * d), int(w * d), int(h * d))

    ox, oy = _orb_local(rig)
    orb_box = (ox - 30, oy - 30, 60, 60)
    before = shot()
    rig.bridge.liveMuted.emit(True)
    assert rig.overlay.timer_active, "the muted look eases in"
    rig.settle()
    assert rig.orb.muted and rig.frame().muted == pytest.approx(1.0)
    after = shot()
    assert crop(after, orb_box) != crop(before, orb_box), "the orb shows it is muted"
    button = rig.overlay.mute_placement()[1]
    assert crop(after, button) != crop(before, button), "the button shows the microphone struck through"
    rig.bridge.liveMuted.emit(False)
    rig.settle()
    assert not rig.orb.muted and rig.frame().muted == 0.0
    assert rig.overlay.mute_shown(), "the button stays: unmuted, it shows the plain microphone again"

    rig.bridge.liveMuted.emit(True)
    rig.settle()
    _talk(rig, "off", 200)
    assert not rig.orb.muted and rig.frame().muted == 0.0, "the end of a conversation clears it"
    _talk(rig, "listening")
    assert not rig.orb.muted and rig.frame().muted == 0.0, "a new conversation starts unmuted"


def test_muted_orb_is_a_still_cue_without_animation(qapp):
    r = Rig(animations=False)
    try:
        _talk(r)
        r.bridge.liveMuted.emit(True)
        r.overlay.tick()
        assert r.frame().muted == 1.0, "with animations off it lands in one step"
        r.settle()
        assert not r.overlay.timer_active
    finally:
        r.close()


@pytest.mark.parametrize("theme_name", ["light", "dark"])
def test_mute_button_paints_in_both_themes_and_dpis(qapp, theme_name):
    from voxling.ui.overlay_paint import paint_mute_button

    pal = theme.palette(theme_name)
    for dpr in (1.0, 1.25):
        shots = []
        for muted in (0.0, 1.0):
            img = QImage(int(80 * dpr), int(80 * dpr), QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(QColor("#808080"))
            p = QPainter(img)
            paint_mute_button(p, (24.0, 24.0, 32.0, 32.0), pal=pal, muted=muted)
            p.end()
            shots.append(img)
        assert shots[0] != shots[1], (theme_name, dpr, "muted looks different")
        c = shots[0].pixelColor(int(40 * dpr), int(28 * dpr))
        assert c != QColor("#808080"), "the glass is there"


def test_mute_spot_takes_a_click_and_reports_hover(offscreen):
    from PySide6.QtCore import QPoint

    from voxling.ui.overlay_hit import MuteSpot

    spot = MuteSpot()
    try:
        clicks, hovers, presses = [], [], []
        spot.clicked.connect(lambda: clicks.append(1))
        spot.hovered.connect(hovers.append)
        spot.pressed.connect(presses.append)
        centre = QPoint(spot.width() // 2, spot.height() // 2)
        QTest.mouseClick(spot, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
        QTest.mouseClick(spot, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, centre)
        QTest.mouseClick(spot, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(1, 1))  # off the disc
        assert clicks == [1] and True in presses and presses[-1] is False
        assert spot.accessibleName() == "Mute microphone"
        spot.set_muted(True)
        assert spot.accessibleName() == "Unmute microphone"
        assert spot.focusPolicy() == Qt.FocusPolicy.NoFocus
    finally:
        spot.close()
        spot.deleteLater()


def test_the_mute_button_takes_a_click_on_real_windows(offscreen):
    from PySide6.QtCore import QPoint

    clock = Clock()
    ctx = AppContext(settings=Settings(), secrets=None, bridge=Bridge())  # type: ignore[arg-type]
    ctx.register_window = lambda hwnd: None
    asked: list[int] = []
    ctx.bridge.muteToggleRequested.connect(lambda: asked.append(1))
    ov = Overlay(ctx, clock=clock, pointer=lambda: (100.0, 100.0), animations=True)
    ov.start()
    try:
        for _ in range(80):
            clock.t += 16
            ov.tick()
        assert ov.mute_spot is None, "made only when a conversation first needs it"
        ctx.bridge.liveState.emit("listening", "")
        for _ in range(40):
            clock.t += 16
            ov.tick()
        spot = ov.mute_spot
        assert spot is not None and spot.isVisible()
        centre = QPoint(spot.width() // 2, spot.height() // 2)
        QTest.mouseClick(spot, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
        assert asked == [1]
        ctx.bridge.liveMuted.emit(True)
        assert spot.accessibleName() == "Unmute microphone"
        # the hit spot sits over the painted button
        mon = ov.home_monitor()
        x, y, w, h = ov.mute_placement()[1]
        assert abs(spot.x() - (mon.qt_x + x + w / 2 - spot.width() / 2)) <= 1
        assert abs(spot.y() - (mon.qt_y + y + h / 2 - spot.height() / 2)) <= 1
        ctx.bridge.liveState.emit("off", "")
        for _ in range(40):
            clock.t += 16
            ov.tick()
        assert not spot.isVisible() and spot.accessibleName() == "Mute microphone"
    finally:
        ov.stop()
