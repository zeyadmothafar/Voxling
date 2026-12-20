"""Play the overlay without the rest of Voxling.

    python -m voxling.ui.demo_overlay              a live conversation and a task, on the real displays
    python -m voxling.ui.demo_overlay --speed 2    the same, twice as fast
    python -m voxling.ui.demo_overlay --snap DIR   render review stills to PNG, show nothing
    python -m voxling.ui.demo_overlay --snap DIR --lang xx-rtl --only sheet-a-light-100
                                                 the same in another interface language (xx: longer
                                                 pseudo-text, xx-rtl: right to left)
    python -m voxling.ui.demo_overlay --measure    measure paint and capture costs, show nothing

The live demo is click-through and never takes focus; the confirmation it
shows is answered by the script (clicking it yourself is harmless).

The stills composite the overlay over a made-up desktop (a blurred colour
field, a white document and a dark app), which also stands in for the screen
behind the glass, so the glass can be judged over light, dark and busy
backdrops without reading the real screen.
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageFilter
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from ..core.config import Settings
from . import theme
from .bridge import AppContext, Bridge
from .overlay import Overlay
from .overlay_geometry import Monitor
from .overlay_glass import Placed, capsule, contrast, make_material, paint_glass
from .overlay_paint import muted_on_glass, paint_orb_still
from .overlay_pill import MARGIN as PILL_MARGIN

ARABIC = "تم فتح البريد. سأكتب الرسالة إلى سارة الآن وأنتظر موافقتك قبل الإرسال."
CAPTIONS_EN = (
    "Sure.",
    "I opened your mail and started a new message to Sara.",
    "I opened your mail and started a new message to Sara. I attached the report from Monday and wrote that "
    "the numbers are final; tell me if you want to change anything before I send it.",
)
CAPTIONS_AR = (
    "حسنا.",
    "فتحت بريدك وبدأت رسالة جديدة إلى سارة.",
    "فتحت بريدك وبدأت رسالة جديدة إلى سارة. أرفقت تقرير يوم الاثنين وكتبت أن الأرقام نهائية، أخبرني إن أردت "
    "تغيير شيء قبل أن أرسلها.",
)


class _NoSecrets:
    def get(self, name: str) -> str | None:  # pragma: no cover - never used by the overlay
        return None

    def set(self, name: str, value: str) -> None:  # pragma: no cover
        pass

    def delete(self, name: str) -> None:  # pragma: no cover
        pass


def make_context(theme_name: str = "system", companion: bool = True, glass_on: bool = True) -> AppContext:
    settings = Settings()
    settings.theme = theme_name
    settings.companion_enabled = companion
    settings.glass = glass_on
    settings.live_captions = True
    return AppContext(settings=settings, secrets=_NoSecrets(), bridge=Bridge())  # type: ignore[arg-type]


# --------------------------------------------------------------------------- live demo


def run_live(speed: float = 1.0) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    ctx = make_context()
    registered: list[int] = []
    ctx.register_window = registered.append
    overlay = Overlay(ctx)
    overlay.start()
    b = ctx.bridge
    b.confirmAnswered.connect(lambda cid, ok: print(f"confirmAnswered({cid!r}, {ok})"))

    mons = list(overlay.screens.monitors)
    if not mons:
        print("No display found.")
        return 1
    main = overlay.home_monitor() or mons[0]

    def at(m: Monitor, fx: float, fy: float) -> tuple[int, int]:
        x, y = m.to_physical(m.lw * fx, m.lh * fy)
        return int(x), int(y)

    steps: list[tuple[float, Callable[[], None]]] = []
    t = 0.6

    def add(delay: float, fn: Callable[[], None]) -> None:
        nonlocal t
        steps.append((t, fn))
        t += delay

    voice = QTimer()
    voice.setInterval(50)  # the controller sends about 20 a second
    phase = [0.0, "mic"]

    def voice_tick() -> None:
        phase[0] += 0.05
        level = max(0.0, min(1.0, 0.45 + 0.4 * math.sin(phase[0] * 7.0) * math.sin(phase[0] * 2.3)))
        b.voiceLevel.emit(level if phase[1] == "mic" else 0.0, level if phase[1] == "spk" else 0.0)

    voice.timeout.connect(voice_tick)

    def speak(line: str, final: bool) -> None:
        b.caption.emit("voxling", line, final)

    add(1.4, lambda: b.liveState.emit("connecting", ""))
    add(1.6, lambda: (b.liveState.emit("listening", ""), voice.start()))
    add(0.4, lambda: (b.liveState.emit("hearing", ""), phase.__setitem__(1, "mic")))
    add(0.6, lambda: b.caption.emit("you", "open my mail", False))
    add(0.8, lambda: b.caption.emit("you", "open my mail and write to Sara", True))
    add(1.0, lambda: (b.liveState.emit("thinking", ""), phase.__setitem__(1, "")))
    add(0.3, lambda: (b.liveState.emit("speaking", ""), phase.__setitem__(1, "spk")))
    words = CAPTIONS_EN[1].split(" ")
    for i in range(1, len(words) + 1):
        add(0.18, lambda i=i: speak(" ".join(words[:i]), i == len(words)))
    p1, p2 = at(main, 0.32, 0.30), at(main, 0.70, 0.40)
    add(0.3, lambda: (b.liveState.emit("acting", ""), b.companionState.emit("working", ""), phase.__setitem__(1, "")))
    add(1.2, lambda: b.pointerTarget.emit(p1[0], p1[1], 'Click "Mail"'))
    add(1.2, lambda: b.pointerTarget.emit(p2[0], p2[1], 'Click "New message"'))
    add(0.4, lambda: b.inkDraw.emit("circle", [p2[0], p2[1], int(46 * main.dpr)], 1800))
    add(1.6, lambda: b.confirmRequested.emit({
        "id": "c-1", "kind": "risk", "title": 'Click "Send"', "detail": "This sends a message.",
        "timeout_s": 8, "x": p2[0], "y": p2[1],
    }))
    add(0.4, lambda: b.companionState.emit("paused", "Waiting for you"))
    add(2.4, lambda: (b.confirmResolved.emit("c-1"), b.companionState.emit("working", "")))
    add(0.6, lambda: (b.pointerRelease.emit(), b.companionState.emit("done", "")))
    add(0.4, lambda: b.bubble.emit("Your code is 482 913", 3000))
    add(2.4, lambda: (b.liveState.emit("listening", ""), b.companionState.emit("idle", "")))
    add(1.6, lambda: b.liveState.emit("reconnecting", "Reconnecting"))
    add(2.0, lambda: b.liveState.emit("error", "Could not reach Google"))
    add(1.4, lambda: (voice.stop(), b.liveState.emit("off", "")))

    def finish() -> None:
        voice.stop()
        overlay.stop()
        app.quit()

    for when, fn in steps:
        QTimer.singleShot(int(when * 1000 / speed), fn)
    QTimer.singleShot(int((t + 1.5) * 1000 / speed), finish)
    app.exec()
    print(f"demo finished; {len(registered)} window(s) registered")
    return 0


# --------------------------------------------------------------------------- a made-up desktop


def desktop(w: float, h: float, dpr: float, kind: str = "busy", dark_wall: bool = False) -> Image.Image:
    """A stand-in for someone's screen, in physical px.

    busy: wallpaper, a white document on the left, a dark app on the right.
    white / dark / wallpaper: one of those, edge to edge.
    """
    pw, ph = max(1, int(round(w * dpr))), max(1, int(round(h * dpr)))
    im = Image.new("RGB", (pw, ph), (18, 22, 34) if dark_wall else (40, 90, 170))
    d = ImageDraw.Draw(im)
    for cx, cy, r, col in ((0.18, 0.25, 0.42, (255, 120, 60)), (0.72, 0.2, 0.38, (60, 200, 255)),
                           (0.55, 0.85, 0.5, (160, 80, 255)), (0.1, 0.9, 0.3, (40, 220, 140))):
        d.ellipse([pw * (cx - r / 2), ph * (cy - r), pw * (cx + r / 2), ph * (cy + r)], fill=col)
    im = im.filter(ImageFilter.GaussianBlur(max(20, min(pw, ph) // 5)))
    d = ImageDraw.Draw(im)
    s = dpr

    def document(x0: float, y0: float, x1: float, y1: float) -> None:
        d.rounded_rectangle([x0, y0, x1, y1], int(8 * s), fill=(252, 252, 250))
        y, i = y0 + 18 * s, 0
        while y < y1 - 14 * s:
            d.rectangle([x0 + 18 * s, y, x0 + 18 * s + (x1 - x0 - 36 * s) * (0.55 + 0.4 * ((i * 37) % 10) / 10), y + 6 * s],
                        fill=(40, 44, 52))
            y += 17 * s
            i += 1

    def app(x0: float, y0: float, x1: float, y1: float) -> None:
        d.rounded_rectangle([x0, y0, x1, y1], int(8 * s), fill=(24, 26, 32))
        y, i = y0 + 16 * s, 0
        while y < y1 - 22 * s:
            d.rounded_rectangle([x0 + 16 * s, y, x0 + 16 * s + (x1 - x0 - 32 * s) * (0.45 + 0.1 * (i % 4)), y + 16 * s], int(5 * s),
                                fill=[(255, 92, 92), (255, 196, 60), (70, 200, 120), (90, 140, 255)][i % 4])
            y += 30 * s
            i += 1

    if kind == "white":
        document(-20, -20, pw + 20, ph + 20)
    elif kind == "dark":
        app(-20, -20, pw + 20, ph + 20)
    elif kind == "busy":
        document(pw * 0.03, ph * 0.06, pw * 0.44, ph * 0.80)
        app(pw * 0.60, ph * 0.18, pw * 0.98, ph * 0.94)
    return im


def to_qimage(im: Image.Image, dpr: float) -> QImage:
    rgba = im.convert("RGBA")
    q = QImage(rgba.tobytes("raw", "BGRA"), rgba.width, rgba.height, rgba.width * 4, QImage.Format.Format_ARGB32).copy()
    q.setDevicePixelRatio(dpr)
    return q


def crop(im: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    x, y, w, h = box
    out = Image.new("RGB", (w, h), im.getpixel((min(max(0, x), im.width - 1), min(max(0, y), im.height - 1))))
    sx0, sy0 = max(0, x), max(0, y)
    sx1, sy1 = min(im.width, x + w), min(im.height, y + h)
    if sx1 > sx0 and sy1 > sy0:
        out.paste(im.crop((sx0, sy0, sx1, sy1)), (sx0 - x, sy0 - y))
    return out


# --------------------------------------------------------------------------- the stage


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Stage:
    """A headless overlay on one made-up display, stepped by hand."""

    def __init__(
        self, dpr: float, theme_name: str, w: float, h: float, kind: str = "busy", *, glass_on: bool = True,
        animations: bool = True, work: tuple[float, float, float, float] | None = None, dark_wall: bool = False,
    ):
        self.clock = _Clock()
        self.mon = Monitor("STAGE", 0, 0, int(round(w * dpr)), int(round(h * dpr)), dpr, work=work, primary=True)
        self.desk = desktop(self.mon.lw, self.mon.lh, dpr, kind, dark_wall)
        source = (lambda box: crop(self.desk, box)) if glass_on else None
        self.ctx = make_context(theme_name, glass_on=glass_on)
        self.overlay = Overlay(
            self.ctx, clock=self.clock, pointer=lambda: self.mon.to_physical(self.mon.lw / 2, self.mon.lh / 2),
            monitors=[self.mon], animations=animations, capture_source=source,
        )
        self.overlay.capture._clock = lambda: self.clock.t / 1000.0
        self.overlay.start()
        self.bridge = self.ctx.bridge

    def px(self, lx: float, ly: float) -> tuple[int, int]:
        x, y = self.mon.to_physical(lx, ly)
        return int(round(x)), int(round(y))

    def run(self, ms: float, step: float = 16.0, mic: float | None = None, spk: float | None = None) -> None:
        end = self.clock.t + ms
        while self.clock.t < end:
            self.clock.t = min(end, self.clock.t + step)
            if mic is not None or spk is not None:
                self.bridge.voiceLevel.emit(mic or 0.0, spk or 0.0)
            self.overlay.capture.pump(force=False)
            self.overlay.tick()

    def render(self, include_desk: bool = True) -> QImage:
        m = self.mon
        img = QImage(m.w, m.h, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(m.dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        if include_desk:
            p.drawImage(QRectF(0, 0, m.lw, m.lh), to_qimage(self.desk, m.dpr))
        self.paint_on(p)
        p.end()
        return img

    def paint_on(self, p: QPainter) -> None:
        self.overlay.capture.pump(force=True)
        self.overlay.tick()
        self.overlay.paint(p, self.mon)
        place = self.overlay.pill_placement()
        if place is not None and self.overlay.pill is not None:
            p.save()
            p.translate(place[1][0] - PILL_MARGIN, place[1][1] - PILL_MARGIN)
            self.overlay.pill.paint(p)
            p.restore()

    def close(self) -> None:
        self.overlay.stop()


# --------------------------------------------------------------------------- orb states

ORB_STATES: tuple[tuple[str, str, str, str], ...] = (
    # name, live state, task state, how to drive the level
    ("idle", "off", "idle", ""),
    ("connecting", "connecting", "idle", ""),
    ("listening", "listening", "idle", ""),
    ("hearing", "hearing", "idle", "mic"),
    ("thinking", "thinking", "idle", ""),
    ("speaking", "speaking", "idle", "spk"),
    ("acting", "acting", "working", "target"),
    ("reconnecting", "reconnecting", "idle", ""),
    ("error", "error", "idle", ""),
    ("paused", "listening", "paused", ""),
    ("done", "listening", "done", ""),
    ("muted", "listening", "idle", "muted"),
)
CELL = 132.0  # DIPs


def _cell_stage(dpr: float, theme_name: str, kind: str, glass_on: bool = True, animations: bool = True) -> Stage:
    # The work area is chosen so the orb's home is the cell's centre.
    work = (0.0, 0.0, CELL, CELL / 2.0 + 28.0 + 28.0)
    return Stage(dpr, theme_name, CELL, CELL, kind, glass_on=glass_on, animations=animations, work=work)


def drive_state(s: Stage, name: str, level: float = 0.6, settle_ms: float = 900.0) -> None:
    _, live, task, how = next(x for x in ORB_STATES if x[0] == name)
    s.run(600)
    s.bridge.liveState.emit(live, "")
    s.bridge.companionState.emit(task, "")
    if how == "muted":
        s.bridge.liveMuted.emit(True)
    if how == "target":
        s.run(100)
        s.bridge.pointerTarget.emit(*s.px(CELL / 2.0, CELL / 2.0), "")
    if how == "mic":
        s.run(settle_ms, mic=level)
    elif how == "spk":
        s.run(settle_ms, spk=level)
    else:
        s.run(settle_ms if name != "done" else 500.0)


def render_orbs(dpr: float, theme_name: str, glass_on: bool = True, animations: bool = True) -> QImage:
    """Every state (columns) over a white document, a dark app and a busy wallpaper (rows).

    ``animations=False`` is what someone who turned off "Show animations in
    Windows" sees: every state as a still, nothing moving.
    """
    kinds = ("white", "dark", "wallpaper")
    cols = len(ORB_STATES)
    head = 18.0
    img = QImage(int(round(cols * CELL * dpr)), int(round((len(kinds) * CELL + head) * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(QColor("#0C0D10"))
    p = QPainter(img)
    for r, kind in enumerate(kinds):
        for c, (name, *_rest) in enumerate(ORB_STATES):
            s = _cell_stage(dpr, theme_name, kind, glass_on, animations)
            try:
                drive_state(s, name)
                cell = s.render()
            finally:
                s.close()
            cell.setDevicePixelRatio(dpr)
            p.drawImage(QPointF(c * CELL, head + r * CELL), cell)
    p.setPen(QColor(255, 255, 255, 220))
    p.setFont(theme.font(8, 600))
    for c, (name, *_rest) in enumerate(ORB_STATES):
        p.drawText(QRectF(c * CELL + 6, 2, CELL - 12, 14), Qt.AlignmentFlag.AlignLeft, name)
    p.end()
    return img


STILL_SIZES = (40.0, 56.0)


def render_stills(dpr: float, theme_name: str) -> QImage:
    """``paint_orb_still`` for every state (columns) at 40 and 56 DIPs, over a
    white document, a dark app and a busy wallpaper (rows): what a window
    painting the orb as an icon gets."""
    kinds = ("white", "dark", "wallpaper")
    states = [name for name, *_rest in ORB_STATES]
    cell_w, cell_h, head = 96.0, 100.0, 18.0
    rows = [(k, d) for k in kinds for d in STILL_SIZES]
    W, H = len(states) * cell_w, head + len(rows) * cell_h
    img = QImage(int(round(W * dpr)), int(round(H * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(QColor("#0C0D10"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    dark = theme_name == "dark"
    for r, (kind, d) in enumerate(rows):
        y = head + r * cell_h
        band = desktop(W, cell_h, dpr, kind, dark_wall=dark)
        p.drawImage(QRectF(0, y, W, cell_h), to_qimage(band, dpr))
        for c, name in enumerate(states):
            paint_orb_still(p, QPointF(c * cell_w + cell_w / 2.0, y + cell_h / 2.0), d / 2.0, name, dark=dark, dpr=dpr)
        p.setPen(QColor(255, 255, 255, 200) if kind != "white" else QColor(0, 0, 0, 170))
        p.setFont(theme.font(7, 500))
        p.drawText(QRectF(4, y + 2, 80, 12), Qt.AlignmentFlag.AlignLeft, f"{int(d)} px")
    p.setPen(QColor(255, 255, 255, 220))
    p.setFont(theme.font(8, 600))
    for c, name in enumerate(states):
        p.drawText(QRectF(c * cell_w + 6, 2, cell_w - 12, 14), Qt.AlignmentFlag.AlignLeft, name)
    p.end()
    return img


def render_levels(dpr: float, theme_name: str) -> QImage:
    """Hearing: the rim at rising mic levels over time. Speaking: the light at rising speaker levels."""
    levels = (0.0, 0.15, 0.35, 0.6, 0.85, 1.0)
    rows = (("hearing", "mic"), ("hearing", "mic-later"), ("speaking", "spk"))
    img = QImage(int(round(len(levels) * CELL * dpr)), int(round(len(rows) * CELL * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    p = QPainter(img)
    for r, (state, how) in enumerate(rows):
        for c, level in enumerate(levels):
            s = _cell_stage(dpr, theme_name, "wallpaper")
            try:
                drive_state(s, state, level, settle_ms=500.0 if how != "mic-later" else 1700.0)
                cell = s.render()
            finally:
                s.close()
            cell.setDevicePixelRatio(dpr)
            p.drawImage(QPointF(c * CELL, r * CELL), cell)
            p.setPen(QColor(255, 255, 255, 210))
            p.setFont(theme.font(7.5, 500))
            p.drawText(QRectF(c * CELL + 6, r * CELL + 4, CELL - 12, 14), Qt.AlignmentFlag.AlignLeft, f"{state} {level:.2f}")
    p.end()
    return img


# --------------------------------------------------------------------------- scenes

SCENE_W, SCENE_H = 600.0, 300.0
Scene = tuple[str, Callable[[Stage], None]]


def _caption_scene(lines: tuple[str, ...], index: int, you: str = "") -> Callable[[Stage], None]:
    def script(s: Stage) -> None:
        s.bridge.liveState.emit("speaking", "")
        s.run(300)
        if you:
            s.bridge.caption.emit("you", you, True)
        words = lines[index].split(" ")
        for i in range(1, len(words) + 1):
            s.bridge.caption.emit("voxling", " ".join(words[:i]), False)
            s.run(60, spk=0.5)
        s.run(500, spk=0.4)

    return script


def _label(s: Stage) -> None:
    s.bridge.liveState.emit("acting", "")
    s.bridge.companionState.emit("working", "")
    s.run(300)
    s.bridge.pointerTarget.emit(*s.px(170, 110), 'Click "New message"')
    s.run(1500)


def _label_rtl(s: Stage) -> None:
    s.bridge.liveState.emit("acting", "")
    s.bridge.companionState.emit("working", "")
    s.run(300)
    s.bridge.pointerTarget.emit(*s.px(430, 120), "انقر على «إرسال»")
    s.run(1500)


def _say(s: Stage) -> None:
    s.bridge.liveState.emit("speaking", "")
    s.bridge.bubble.emit("Your code is 482 913. It works for ten minutes.", 0)
    s.run(800, spk=0.3)


def _say_rtl(s: Stage) -> None:
    s.bridge.liveState.emit("listening", "")
    s.bridge.bubble.emit("العنوان: ١٢ شارع النيل، الدقي، الجيزة", 0)
    s.run(800)


def _pill(state: str) -> Callable[[Stage], None]:
    def script(s: Stage) -> None:
        s.bridge.liveState.emit("listening", "")
        s.bridge.companionState.emit("paused", "Waiting for you")
        target = s.px(300, 90) if state != "home" else (None, None)
        drive = state == "home"
        s.bridge.confirmRequested.emit({
            "id": "c-1", "kind": "drive" if drive else "risk",
            "title": "This step needs the real pointer" if drive else 'Click "Send"',
            "detail": "Voxling will move your mouse to drag the file." if drive else "This sends a message to Sara.",
            "timeout_s": 30, "x": target[0], "y": target[1],
        })
        s.run(26000 if state == "urgent" else 900, step=50)
        pill = s.overlay.pill
        if pill is not None:
            if state in ("hover", "pressed"):
                pill._hover = "primary"
                pill._pressed = "primary" if state == "pressed" else ""
            if state == "hover-cancel":
                pill._hover = "cancel"
            if state == "focus":
                pill.focus_button = "primary"
        s.run(50)

    return script


def _ink(s: Stage) -> None:
    d = s.mon.dpr
    s.bridge.liveState.emit("listening", "")
    s.bridge.inkDraw.emit("circle", [*s.px(110, 100), int(44 * d)], 0)
    s.bridge.inkDraw.emit("arrow", [*s.px(220, 210), *s.px(320, 120)], 0)
    s.bridge.inkDraw.emit("highlight", [*s.px(380, 70), int(160 * d), int(40 * d)], 0)
    s.run(700)


def _error_label(s: Stage) -> None:
    s.bridge.liveState.emit("error", "Could not reach Google. Check your connection.")
    s.run(900)


def _paused_home(s: Stage) -> None:
    s.bridge.liveState.emit("listening", "")
    s.bridge.companionState.emit("paused", "Waiting for you")
    s.run(900)


SCENES: tuple[Scene, ...] = (
    ("caption-en-short", _caption_scene(CAPTIONS_EN, 0, "open my mail")),
    ("caption-en-medium", _caption_scene(CAPTIONS_EN, 1, "open my mail and write to Sara")),
    ("caption-en-long", _caption_scene(CAPTIONS_EN, 2)),
    ("caption-ar-short", _caption_scene(CAPTIONS_AR, 0, "افتح بريدي")),
    ("caption-ar-medium", _caption_scene(CAPTIONS_AR, 1, "افتح بريدي واكتب إلى سارة")),
    ("caption-ar-long", _caption_scene(CAPTIONS_AR, 2)),
    ("say", _say),
    ("say-rtl", _say_rtl),
    ("label", _label),
    ("label-rtl", _label_rtl),
    ("pill", _pill("rest")),
    ("pill-hover", _pill("hover")),
    ("pill-pressed", _pill("pressed")),
    ("pill-focus", _pill("focus")),
    ("pill-urgent", _pill("urgent")),
    ("pill-drive-home", _pill("home")),
    ("ink", _ink),
    ("error-label", _error_label),
)


def _mute(live: str, muted: bool, hover: bool = False, captions: bool = False) -> Callable[[Stage], None]:
    """The mute button beside the resting orb during a conversation (and the muted orb)."""
    def script(s: Stage) -> None:
        s.bridge.liveState.emit(live, "")
        s.run(300)
        if captions:
            s.bridge.caption.emit("you", "open my mail", True)
            s.bridge.caption.emit("voxling", "Opening your mail now.", True)
        if muted:
            s.bridge.liveMuted.emit(True)
        if hover:
            s.overlay._mute_hovered(True)
        s.run(700, spk=0.3 if live == "speaking" else None)

    return script


def _mute_then_unmuted(s: Stage) -> None:
    s.bridge.liveState.emit("listening", "")
    s.run(300)
    s.bridge.liveMuted.emit(True)
    s.run(500)
    s.bridge.liveMuted.emit(False)
    s.run(500)


def _mute_reconnecting(s: Stage) -> None:
    s.bridge.liveState.emit("reconnecting", "Reconnecting")
    s.bridge.liveMuted.emit(True)
    s.run(900)


MUTE_SCENES: tuple[Scene, ...] = (
    ("mute-listening", _mute("listening", False)),
    ("mute-hover", _mute("listening", False, hover=True)),
    ("muted-listening", _mute("listening", True)),
    ("muted-speaking", _mute("speaking", True, captions=True)),
    ("muted-then-unmuted", _mute_then_unmuted),
    ("muted-reconnecting-label", _mute_reconnecting),
)


def render_scene(name: str, dpr: float, theme_name: str, glass_on: bool = True, dark_wall: bool = False) -> QImage:
    fn = next(f for n, f in SCENES + MUTE_SCENES if n == name)
    s = Stage(dpr, theme_name, SCENE_W, SCENE_H, "busy", glass_on=glass_on, dark_wall=dark_wall)
    try:
        fn(s)
        return s.render()
    finally:
        s.close()


def render_sheet(dpr: float, theme_name: str, names: list[str], columns: int = 3, glass_on: bool = True) -> QImage:
    gap = 6.0
    rows = math.ceil(len(names) / columns)
    W = columns * SCENE_W + (columns + 1) * gap
    H = rows * SCENE_H + (rows + 1) * gap
    sheet = QImage(int(round(W * dpr)), int(round(H * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    sheet.setDevicePixelRatio(dpr)
    sheet.fill(QColor("#0C0D10"))
    p = QPainter(sheet)
    for i, name in enumerate(names):
        x = gap + (i % columns) * (SCENE_W + gap)
        y = gap + (i // columns) * (SCENE_H + gap)
        img = render_scene(name, dpr, theme_name, glass_on, dark_wall=theme_name == "dark")
        img.setDevicePixelRatio(dpr)
        p.drawImage(QPointF(x, y), img)
        p.setPen(QColor(255, 255, 255, 220))
        p.setFont(theme.font(8, 600))
        p.drawText(QRectF(x + 8, y + 4, SCENE_W, 16), Qt.AlignmentFlag.AlignLeft, name)
    p.end()
    return sheet


# --------------------------------------------------------------------------- strips


def _strip(dpr: float, frames: list[QImage], cell_w: float, cell_h: float, labels: list[str]) -> QImage:
    img = QImage(int(round(len(frames) * cell_w * dpr)), int(round(cell_h * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    p = QPainter(img)
    for i, f in enumerate(frames):
        f.setDevicePixelRatio(dpr)
        p.drawImage(QPointF(i * cell_w, 0), f)
        p.setPen(QColor(255, 255, 255, 210))
        p.setFont(theme.font(7.5, 500))
        p.drawText(QRectF(i * cell_w + 5, 3, cell_w, 14), Qt.AlignmentFlag.AlignLeft, labels[i])
    p.end()
    return img


def strip_wake(dpr: float, theme_name: str) -> QImage:
    """Off to listening: the bead wakes, grows and the liquid starts to move."""
    s = _cell_stage(dpr, theme_name, "wallpaper")
    frames, labels = [], []
    try:
        s.run(800)
        frames.append(s.render())
        labels.append("off")
        s.bridge.liveState.emit("connecting", "")
        for i in range(8):
            s.run(80)
            frames.append(s.render())
            labels.append(f"conn +{(i + 1) * 80}")
        s.bridge.liveState.emit("listening", "")
        for i in range(3):
            s.run(240)
            frames.append(s.render())
            labels.append(f"listen +{(i + 1) * 240}")
    finally:
        s.close()
    return _strip(dpr, frames, CELL, CELL, labels)


def strip_hear(dpr: float, theme_name: str) -> QImage:
    """Listening to hearing at a rising level (the level arrives 20 times a second, as it does live)."""
    s = _cell_stage(dpr, theme_name, "wallpaper")
    frames, labels = [], []
    try:
        s.bridge.liveState.emit("listening", "")
        s.run(1200)
        frames.append(s.render())
        labels.append("listening")
        s.bridge.liveState.emit("hearing", "")
        for i in range(11):
            level = min(1.0, 0.1 + i * 0.09)
            s.run(50, step=16, mic=level)
            frames.append(s.render())
            labels.append(f"+{(i + 1) * 50}ms m{level:.2f}")
    finally:
        s.close()
    return _strip(dpr, frames, CELL, CELL, labels)


def strip_flight(dpr: float, theme_name: str) -> QImage:
    """The flight to a target and the landing as a ring, frame by frame (cropped around the orb)."""
    W, H = 560.0, 260.0
    s = Stage(dpr, theme_name, W, H, "busy", dark_wall=theme_name == "dark")
    frames, labels = [], []
    crop_w = 140.0
    try:
        s.bridge.liveState.emit("acting", "")
        s.bridge.companionState.emit("working", "")
        s.run(800)
        s.bridge.pointerTarget.emit(*s.px(120, 70), 'Click "Mail"')
        for i in range(12):
            s.run(55 if i < 10 else 300)
            full = s.render()
            f = s.overlay.orb_frame()
            cx, cy = s.mon.to_local(f.x, f.y)
            x0 = min(max(0.0, cx - crop_w / 2), W - crop_w)
            y0 = min(max(0.0, cy - crop_w / 2), H - crop_w)
            part = full.copy(QRect(int(x0 * dpr), int(y0 * dpr), int(crop_w * dpr), int(crop_w * dpr)))
            frames.append(part)
            labels.append(f"+{(i + 1) * 55 if i < 10 else 550 + (i - 9) * 300}ms")
    finally:
        s.close()
    return _strip(dpr, frames, crop_w, crop_w, labels)


def render_flight_exposure(dpr: float, theme_name: str) -> QImage:
    """The whole flight as a multiple exposure over one scene."""
    W, H = 560.0, 260.0
    s = Stage(dpr, theme_name, W, H, "busy", dark_wall=theme_name == "dark")
    try:
        s.bridge.liveState.emit("acting", "")
        s.bridge.companionState.emit("working", "")
        s.run(800)
        img = QImage(s.mon.w, s.mon.h, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        p = QPainter(img)
        p.drawImage(QRectF(0, 0, W, H), to_qimage(s.desk, dpr))
        s.bridge.pointerTarget.emit(*s.px(120, 70), 'Click "Mail"')
        for _ in range(10):
            s.run(50)
            s.overlay.paint(p, s.mon)
        s.run(700)
        s.paint_on(p)
        p.end()
        return img
    finally:
        s.close()


def render_two_displays(theme_name: str) -> QImage:
    """A 100 % display at negative x beside a 125 % display: the orb at home on the left one, with a caption."""
    left =Monitor("LEFT", -560, 0, 560, 340, 1.0, work=(0.0, 0.0, 560.0, 300.0), key=0)
    right = Monitor("RIGHT", 0, 0, 700, 425, 1.25, primary=True, key=1)
    desks = {m.key: desktop(m.lw, m.lh, m.dpr, "busy", theme_name == "dark") for m in (left, right)}

    def source(box):
        m = left if box[0] < 0 else right
        x, y, w, h = box
        return crop(desks[m.key], (x - m.x, y - m.y, w, h))

    clock = _Clock()
    ctx = make_context(theme_name)
    ov = Overlay(ctx, clock=clock, pointer=lambda: (-300.0, 200.0), monitors=[left, right], animations=True, capture_source=source)
    ov.capture._clock = lambda: clock.t / 1000.0
    ov.start()
    try:
        def run(ms: float) -> None:
            end = clock.t + ms
            while clock.t < end:
                clock.t = min(end, clock.t + 16.0)
                ov.capture.pump(force=False)
                ov.tick()

        ctx.bridge.liveState.emit("speaking", "")
        run(300)
        words = CAPTIONS_EN[2].split(" ")
        for i in range(1, len(words) + 1):
            ctx.bridge.caption.emit("voxling", " ".join(words[:i]), False)
            run(30)
        ctx.bridge.caption.emit("you", "write to Sara and attach the report", True)
        run(600)
        ov.capture.pump(force=True)
        ov.tick()
        sheet = QImage(left.w + right.w, max(left.h, right.h), QImage.Format.Format_ARGB32_Premultiplied)
        sheet.fill(QColor("#0C0D10"))
        p = QPainter(sheet)
        x = 0
        for m in (left, right):
            img = QImage(m.w, m.h, QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(m.dpr)
            q = QPainter(img)
            q.drawImage(QRectF(0, 0, m.lw, m.lh), to_qimage(desks[m.key], m.dpr))
            ov.paint(q, m)
            q.end()
            img.setDevicePixelRatio(1.0)
            p.drawImage(x, 0, img)
            x += m.w
        p.end()
        return sheet
    finally:
        ov.stop()


# --------------------------------------------------------------------------- contrast


def measure_contrast(dpr: float = 1.25) -> list[str]:
    """Body text on caption glass over a white page, a dark app and a busy wallpaper, both themes.

    Renders the glass alone, then takes the worst pixel under where text goes.
    """
    rows = []
    w, h = 300.0, 40.0
    for theme_name in ("light", "dark"):
        pal = theme.LIGHT if theme_name == "light" else theme.DARK
        dark = theme_name == "dark"
        for kind in ("white", "dark", "wallpaper", "busy"):
            desk = desktop(w + 40, h + 40, dpr, kind, dark_wall=dark)
            behind = desk.crop((int(20 * dpr), int(20 * dpr), int((20 + w) * dpr), int((20 + h) * dpr)))
            for live in (True, False):
                img = QImage(int(w * dpr), int(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
                img.setDevicePixelRatio(dpr)
                p = QPainter(img)
                p.drawImage(QRectF(0, 0, w, h), to_qimage(behind, dpr))
                rect = QRectF(0, 0, w, h)
                mat = make_material(behind, (0, 0, int(w * dpr), int(h * dpr)), dpr, "thin", 1)
                paint_glass(p, capsule(rect), rect, level="thin", dark=dark, placed=Placed(mat, rect) if live else None,
                            clarity=1.0 if live else 0.0, text=True)
                p.end()
                worst = {"text": 99.0, "muted": 99.0}
                for yy in range(int(10 * dpr), int(30 * dpr), 2):
                    for xx in range(int(20 * dpr), int(280 * dpr), 3):
                        c = img.pixelColor(xx, yy)
                        worst["text"] = min(worst["text"], contrast(theme.color(pal.text), c))
                        worst["muted"] = min(worst["muted"], contrast(muted_on_glass(pal), c))
                rows.append(f"{theme_name:5} glass over {kind:9} {'live   ' if live else 'frosted'}: text {worst['text']:.2f}:1, muted {worst['muted']:.2f}:1")
    return rows


# --------------------------------------------------------------------------- costs


def measure(seconds: float = 12.0) -> list[str]:
    """Paint and capture costs. Reads the real screen for the capture numbers; shows nothing."""
    out = []
    # Paint: a live, rippling orb on a 2560x1440 display at 125 %, repainting only its own rectangle.
    mon = Monitor("M", 0, 0, 2560, 1440, 1.25, work=(0.0, 0.0, 2048.0, 1112.0), primary=True)
    desk = desktop(mon.lw, mon.lh, mon.dpr, "busy")
    clock = _Clock()
    ctx = make_context("light")
    ov = Overlay(ctx, clock=clock, pointer=lambda: (1280.0, 720.0), monitors=[mon], animations=True,
                 capture_source=lambda box: crop(desk, box))
    ov.capture._clock = lambda: clock.t / 1000.0
    ov.start()
    target = QImage(mon.w, mon.h, QImage.Format.Format_ARGB32_Premultiplied)
    target.setDevicePixelRatio(mon.dpr)
    target.fill(Qt.GlobalColor.transparent)
    try:
        ctx.bridge.liveState.emit("hearing", "")
        for _ in range(60):
            clock.t += 17
            ctx.bridge.voiceLevel.emit(0.5, 0.0)
            ov.capture.pump(force=False)
            ov.tick()
        ticks = paints = 0
        tick_s = paint_s = 0.0
        areas = []
        for i in range(300):
            clock.t += 17
            ctx.bridge.voiceLevel.emit(0.3 + 0.3 * math.sin(i / 5.0), 0.0)
            t0 = time.perf_counter()
            ov.tick()
            tick_s += time.perf_counter() - t0
            ticks += 1
            for box in ov.dirty_log.get(mon.key, []):
                areas.append(box[2] * box[3])
                p = QPainter(target)
                clip = QRectF(*box).toAlignedRect()
                p.setClipRect(clip)
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
                p.fillRect(clip, Qt.GlobalColor.transparent)
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
                t0 = time.perf_counter()
                ov.paint(p, mon, clip)
                paint_s += time.perf_counter() - t0
                paints += 1
                p.end()
        full = mon.lw * mon.lh
        out.append(f"hearing orb, live glass: model step {tick_s / ticks * 1000:.2f} ms/frame, paint {paint_s / max(1, paints) * 1000:.2f} ms/frame")
        out.append(f"  repainted area per frame: {max(areas):.0f} DIP^2 at most = {max(areas) / full * 100:.2f}% of the display")
        out.append(f"  at 60 fps that is about {(tick_s / ticks + paint_s / max(1, paints)) * 60 * 100:.1f}% of one core (plus Qt's flush)")
    finally:
        ov.stop()

    # Capture: the real screen through the real grabber, in the regions the orb uses.
    try:
        from .overlay_backdrop import CaptureHub

        for label, interval in (("resting orb (2.5/s)", 400.0), ("live orb (15/s)", 66.0)):
            hub = CaptureHub(None)
            box = (1200.0, 1300.0, 96.0, 96.0)  # physical px near the bottom centre
            hub.set_region("orb", box, 1.25, interval, "thin")
            c0, t0 = time.process_time(), time.perf_counter()
            hub.set_enabled(True)
            time.sleep(seconds)
            hub.set_enabled(False)
            cpu, wall = time.process_time() - c0, time.perf_counter() - t0
            out.append(
                f"capture, {label}: {hub.grabs} grabs, {hub.renders} renders in {wall:.1f} s; "
                f"process CPU {cpu * 1000:.0f} ms = {cpu / wall * 100:.2f}% of one core (clock resolution 15.6 ms); "
                f"unchanged-check {hub.compare_s / max(1, hub.grabs - hub.renders) * 1000:.2f} ms each"
            )
            hub.close()
    except Exception as exc:  # noqa: BLE001
        out.append(f"capture not measured: {exc}")
    # A new material when what is behind changed (blur, vivid, lens, to QImage).
    from .overlay_glass import make_material

    for size in (96, 160, 560):
        behind = desk.crop((100, 100, 100 + size, 100 + min(size, 120)))
        t0 = time.perf_counter()
        for i in range(20):
            make_material(behind, (0, 0, behind.width, behind.height), 1.25, "thin", i)
        out.append(f"new glass for a {behind.width}x{behind.height} px region: {(time.perf_counter() - t0) / 20 * 1000:.2f} ms")
    return out


# --------------------------------------------------------------------------- driver


def zoom(img: QImage, factor: int) -> QImage:
    out = img.scaled(img.width() * factor, img.height() * factor, Qt.AspectRatioMode.IgnoreAspectRatio,
                     Qt.TransformationMode.FastTransformation)
    out.setDevicePixelRatio(1.0)
    return out


def run_snap(directory: str, only: str = "", lang: str = "") -> int:
    # The real platform plugin (for the real fonts); no window is ever shown.
    from . import i18n

    app = QApplication.instance() or QApplication(sys.argv[:1])
    if lang:
        i18n.set_language(lang)
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    def save(name: str, make: Callable[[], QImage]) -> None:
        if only and not any(part in name for part in only.split(",")):
            return
        path = out / name
        make().save(str(path))
        written.append(path)
        print(path, flush=True)

    names = [n for n, _ in SCENES]
    for dpr in (1.0, 1.25):
        tag = "100" if dpr == 1.0 else "125"
        for th in ("light", "dark"):
            save(f"orbs-{th}-{tag}.png", lambda: render_orbs(dpr, th))
            save(f"sheet-a-{th}-{tag}.png", lambda: render_sheet(dpr, th, names[:9]))
            save(f"sheet-b-{th}-{tag}.png", lambda: render_sheet(dpr, th, names[9:]))
            save(f"sheet-mute-{th}-{tag}.png", lambda: render_sheet(dpr, th, [n for n, _ in MUTE_SCENES]))
    for th in ("light", "dark"):
        save(f"levels-{th}-125.png", lambda: render_levels(1.25, th))
        save(f"strip-wake-{th}-125.png", lambda: strip_wake(1.25, th))
        save(f"strip-hear-{th}-125.png", lambda: strip_hear(1.25, th))
        save(f"strip-flight-{th}-125.png", lambda: strip_flight(1.25, th))
        save(f"flight-exposure-{th}-125.png", lambda: render_flight_exposure(1.25, th))
        save(f"frosted-orbs-{th}-125.png", lambda: render_orbs(1.25, th, glass_on=False))
        save(f"motion-off-orbs-{th}-125.png", lambda: render_orbs(1.25, th, animations=False))
        save(f"motion-off-frosted-orbs-{th}-125.png", lambda: render_orbs(1.25, th, glass_on=False, animations=False))
        save(f"stills-{th}-125.png", lambda: render_stills(1.25, th))
        save(f"stills-{th}-100.png", lambda: render_stills(1.0, th))
        save(f"frosted-sheet-{th}-125.png", lambda: render_sheet(
            1.25, th, ["caption-en-medium", "caption-ar-long", "pill", "say", "label", "error-label"], glass_on=False))
        save(f"two-displays-{th}.png", lambda: render_two_displays(th))
    if not only or "contrast" in only:
        rows = measure_contrast()
        (out / "contrast.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")
        print("\n".join(rows))
    print(f"{len(written)} still(s) written")
    del app
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m voxling.ui.demo_overlay", description=__doc__.splitlines()[0])
    parser.add_argument("--snap", metavar="DIR", help="render review stills to DIR and show nothing")
    parser.add_argument("--only", default="", help="with --snap: only the stills whose file name contains this")
    parser.add_argument("--measure", action="store_true", help="measure paint and capture costs and show nothing")
    parser.add_argument("--speed", type=float, default=1.0, help="play the live demo faster (2 = twice as fast)")
    parser.add_argument("--lang", default="", help="interface language: en, ar, es, fr, nl, xx (longer) or xx-rtl")
    args = parser.parse_args(argv)
    if args.snap:
        return run_snap(args.snap, args.only, args.lang)
    if args.measure:
        _app = QApplication.instance() or QApplication(sys.argv[:1])
        print("\n".join(measure()))
        del _app
        return 0
    return run_live(max(0.25, args.speed))


if __name__ == "__main__":
    raise SystemExit(main())
