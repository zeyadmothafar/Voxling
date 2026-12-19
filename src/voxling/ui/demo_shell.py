"""Try the shell UI without the rest of Voxling.

    python -m voxling.ui.demo_shell                  the tray, the panel and a scripted fake controller
    python -m voxling.ui.demo_shell --window settings   open one window (panel | onboarding | settings | history)
    python -m voxling.ui.demo_shell --snap DIR       render every window and state to PNG, show nothing, exit
    python -m voxling.ui.demo_shell --snap DIR --lang xx --themes light --scales 1.0
                                                   the same in one language (en, ar, es, fr, nl, or the
                                                   pseudo-languages xx: longer text, xx-rtl: right to left)

Everything runs against a temporary VOXLING_HOME and an in-memory secret store:
the real settings file, Credential Manager and the registry are not touched.
In the demo, a key that contains "good" passes the Test button; any other fails.
Clicking the live button plays a short scripted conversation.

``--snap`` paints each window over a made-up colourful desktop (a blurred
colour field with a white document and a dark app window), because nothing is
on screen to show through the glass. No real screen is read.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path


def _memory_secrets():
    try:
        from voxling.win.credentials import MemorySecretStore  # type: ignore[attr-defined]

        return MemorySecretStore()
    except Exception:
        class _MemorySecrets:
            def __init__(self) -> None:
                self._d: dict[str, str] = {}

            def get(self, name: str) -> str | None:
                return self._d.get(name)

            def set(self, name: str, value: str) -> None:
                self._d[name] = value

            def delete(self, name: str) -> None:
                self._d.pop(name, None)

        return _MemorySecrets()


DEMO_STEPS = [
    'Open "Downloads"',
    'Click "Sort"',
    'Click "Date modified"',
    "Check that the newest file is first",
]

SAMPLE_RUNS = [
    ("Open my Downloads folder and sort by date", "done", "background", 14.2, 60 * 4,
     "Downloads is open and sorted by date, newest first.",
     [("step", 'Open "Downloads"', True, ""), ("step", 'Click "Sort"', True, ""),
      ("step", 'Click "Date modified"', True, ""), ("say", "The newest file is report-final.pdf.", None, "")]),
    ("Send the quarterly report to Lina", "stopped", "drive", 9.0, 60 * 95,
     "Stopped before sending: you pressed Esc twice.",
     [("step", 'Open "Outlook"', True, ""), ("step", 'Click "New mail"', True, ""),
      ("confirm", 'Click "Send"', None, ""), ("step", 'Click "Send"', None, "You stopped Voxling before this step.")]),
    ("Turn on the night light", "failed", "background", 21.7, 60 * 60 * 26,
     "The Settings window needed your mouse, and Voxling may not use it yet.",
     [("step", 'Open "Settings"', True, ""), ("step", 'Click "Display"', True, ""),
      ("step", 'Drag the "Night light" slider', False, "This step needs the real mouse. Let Voxling use your mouse in Settings > Safety.")]),
    ("Show me how to take a screenshot", "done", "guide", 6.5, 60 * 60 * 24 * 3,
     "Press Win+Shift+S, then drag over the part of the screen you want.",
     [("say", "Press Win, Shift and S together.", None, ""), ("say", "Then drag over the part you want.", None, "")]),
    ("افتح مجلد المستندات وابحث عن الفاتورة", "done", "background", 11.0, 60 * 60 * 24 * 9,
     "فتحت مجلد المستندات ووجدت ملف الفاتورة.",
     [("step", 'Open "Documents"', True, ""), ("step", 'Type "فاتورة" in "Search"', True, "")]),
]

ARABIC_CAPTION = ("افتح مجلد التنزيلات ورتّب الملفات حسب تاريخ التعديل، ثم أخبرني باسم أحدث ملف "
                  "وانقله إلى سطح المكتب من فضلك")
ARABIC_REPLY = "حسناً. فتحت مجلد التنزيلات ورتّبته حسب التاريخ. أحدث ملف هو تقرير الربع الأخير."


def write_sample_runs() -> None:
    """A few finished runs so the history window has something to show."""
    from voxling.core.config import runs_dir

    now = time.time()
    for title, state, mode, duration, age, summary, events in SAMPLE_RUNS:
        started = now - age
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
        path = runs_dir() / f"{stamp}-{abs(hash(title)) % 0xFFFFFFFF:08x}.jsonl"
        rows: list[dict] = [{"kind": "start", "t": started, "title": title, "mode": mode,
                             "provider": "gemini:gemini-4-hydrogen"}]
        t = started
        for kind, text, ok, detail in events:
            t += duration / (len(events) + 1)
            row: dict = {"kind": kind, "t": round(t, 3), "text": text}
            if ok is not None:
                row["ok"] = ok
            elif kind == "step":
                row["state"] = "skipped"
            if detail:
                row["detail"] = detail
            rows.append(row)
        rows.append({"kind": "end", "t": started + duration, "state": state, "summary": summary,
                     "duration_s": duration, "input_tokens": 5210, "output_tokens": 186})
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def make_context(theme: str = "system", onboarded: bool = True, with_key: bool = True, settled: bool = False):
    """A Bridge and an AppContext with nothing real behind them. ``settled``
    turns animation off, so a render shows the state a change settles in."""
    from voxling.core.config import Settings
    from voxling.ui import widgets as W
    from voxling.ui.bridge import AppContext, Bridge

    settings = Settings(theme=theme, onboarded=onboarded, disclosure_accepted=onboarded)
    if settled:
        settings.motion = "off"
    secrets = _memory_secrets()
    if with_key:
        info = W.provider_info(settings.vendor())
        if info is not None and info.key_name:
            secrets.set(info.key_name, "good-demo-key")
    return AppContext(settings=settings, secrets=secrets, bridge=Bridge(), version="0.1.0")


def fake_autostart() -> None:
    """Keep the demo away from the real Run key."""
    from voxling.ui import autostart

    state = {"on": False}
    autostart.is_enabled = lambda key_path=None: state["on"]  # type: ignore[assignment]

    def _set(enabled: bool, key_path=None) -> bool:
        state["on"] = bool(enabled)
        return True

    autostart.set_enabled = _set  # type: ignore[assignment]


def build_controller(ctx):
    """A scripted stand-in for the real controller: it answers every signal
    the UI sends, with timers instead of a model."""
    from PySide6.QtCore import QObject, QTimer

    from voxling.core.config import save_settings
    from voxling.ui import widgets as W

    class FakeController(QObject):
        SCRIPT = {
            2: ("hearing", "", ("you", "Open my downloads", False)),
            3: ("hearing", "", ("you", "Open my downloads and sort them by date", True)),
            4: ("thinking", "", None),
            5: ("speaking", "", ("voxling", "Sure. Opening Downloads and sorting it by date.", True)),
            7: ("acting", 'Clicking "Date modified"', None),
            9: ("speaking", "", ("voxling", "Done. The newest file is at the top.", True)),
            11: ("listening", "", None),
        }

        def __init__(self) -> None:
            super().__init__()
            self.ctx = ctx
            b = ctx.bridge
            self._n = 0
            self._task: dict | None = None
            self._tick = QTimer(self)
            self._tick.setInterval(1100)
            self._tick.timeout.connect(self._advance)
            self._mic = QTimer(self)
            self._mic.setInterval(70)
            self._mic.timeout.connect(self._level)
            self._phase = 0.0
            self._live = "off"
            self._live_t = 0
            self._live_tick = QTimer(self)
            self._live_tick.setInterval(1000)
            self._live_tick.timeout.connect(self._live_second)
            self._live_level = QTimer(self)
            self._live_level.setInterval(50)
            self._live_level.timeout.connect(self._live_levels)
            b.submitRequested.connect(self.submit)
            b.stopRequested.connect(self.stop)
            b.modeSelected.connect(self._mode)
            b.settingsSaved.connect(self._saved)
            b.keyCheckRequested.connect(self._check_key)
            b.modelsRequested.connect(self._models)
            b.talkPressed.connect(self._talk_down)
            b.talkReleased.connect(self._talk_up)
            b.liveToggleRequested.connect(self.toggle_live)
            b.demoRequested.connect(lambda: self.submit("A practice run of opening Notepad", mode="dry-run"))

        # tasks
        def submit(self, text: str, mode: str | None = None) -> None:
            self._n += 1
            fail = "fail" in text.lower()
            self._task = {"id": f"t-{self._n}", "title": text, "mode": mode or ctx.settings.mode, "state": "running",
                          "steps": [], "summary": "", "started": time.time(), "_fail": fail}
            ctx.bridge.busyChanged.emit(True)
            ctx.bridge.companionState.emit("thinking", "Thinking")
            self._emit()
            self._tick.start()

        def _emit(self) -> None:
            if self._task is not None:
                ctx.bridge.taskChanged.emit({k: v for k, v in self._task.items() if not k.startswith("_")})

        def _advance(self) -> None:
            task = self._task
            if task is None:
                self._tick.stop()
                return
            steps = task["steps"]
            ctx.bridge.companionState.emit("working", "Working")
            for step in steps:
                if step["state"] == "running":
                    if task["_fail"] and len(steps) == 3:
                        step["state"] = "failed"
                        step["detail"] = "This step needs the real mouse. Let Voxling use your mouse in Settings > Safety."
                        self._finish("failed", "Voxling could not finish: one step needs the real mouse.")
                        ctx.bridge.notice.emit("error", "A step needed the real mouse.",
                                               "Let Voxling use your mouse in Settings > Safety.")
                        return
                    step["state"] = "ok"
            if len(steps) < len(DEMO_STEPS):
                steps.append({"text": DEMO_STEPS[len(steps)], "state": "running", "detail": ""})
                self._emit()
            else:
                self._finish("done", "Done. Downloads is sorted by date, newest first.")

        def _finish(self, state: str, summary: str) -> None:
            if self._task is None:
                return
            self._tick.stop()
            self._task["state"] = state
            self._task["summary"] = summary
            self._emit()
            self._task = None
            ctx.bridge.busyChanged.emit(False)
            ctx.bridge.companionState.emit("done" if state == "done" else "idle", "")
            ctx.bridge.historyChanged.emit()

        def stop(self) -> None:
            if self._task is not None:
                for step in self._task["steps"]:
                    if step["state"] in ("running", "pending"):
                        step["state"] = "skipped"
                self._finish("stopped", "Stopped. Nothing else was done.")
            if self._live not in ("off", "error"):
                self.toggle_live()

        # settings and mode
        def _mode(self, mode: str) -> None:
            ctx.settings.mode = mode
            ctx.bridge.modeChanged.emit(mode)

        def _saved(self) -> None:
            save_settings(ctx.settings)  # the temporary VOXLING_HOME, never the real file
            ctx.bridge.settingsChanged.emit()

        # keys and models
        def _check_key(self, vendor: str, model: str, key: str) -> None:
            info = W.provider_info(vendor)
            saved = ""
            if info is not None and info.key_name:
                saved = ctx.secrets.get(info.key_name) or ""
            use = key or saved
            name = W.short_label(info, vendor)
            if info is not None and not info.key_name:
                ok, message = True, f"{name} is ready."
            elif "good" in use:
                ok, message = True, f"It works. {name} accepted the key."
            else:
                ok, message = False, f"{name} did not accept this key. Check it was copied in full."
            QTimer.singleShot(1200, lambda: ctx.bridge.keyCheckResult.emit(vendor, ok, message))

        def _models(self, vendor: str, _key: str) -> None:
            info = W.provider_info(vendor)
            names = list(info.models) if info else []
            names += [f"{vendor}-large", f"{vendor}-small", f"{vendor}-vision-preview"]
            QTimer.singleShot(900, lambda: ctx.bridge.modelsResult.emit(vendor, names))

        # hold to talk
        def _talk_down(self) -> None:
            self._phase = 0.0
            ctx.bridge.companionState.emit("listening", "Listening")
            self._mic.start()

        def _level(self) -> None:
            import math

            self._phase += 0.35
            ctx.bridge.micLevel.emit(0.35 + 0.3 * math.sin(self._phase) + 0.2 * math.sin(self._phase * 2.7))
            words = "open my downloads and sort by date".split()
            n = min(len(words), int(self._phase / 1.2))
            if n:
                ctx.bridge.transcript.emit(" ".join(words[:n]), False)

        def _talk_up(self) -> None:
            self._mic.stop()
            ctx.bridge.companionState.emit("thinking", "Thinking")
            if self._phase > 1.5:
                ctx.bridge.transcript.emit("Open my downloads and sort by date", True)
                self.submit("Open my downloads and sort by date")
            else:
                ctx.bridge.transcript.emit("", True)
                ctx.bridge.companionState.emit("idle", "")

        # live conversation: a short script on timers
        def _set_live(self, state: str, label: str = "") -> None:
            self._live = state
            ctx.bridge.liveState.emit(state, label)

        def toggle_live(self) -> None:
            if self._live not in ("off", "error"):
                self._live_tick.stop()
                self._live_level.stop()
                self._set_live("off")
                return
            self._live_t = 0
            self._set_live("connecting")
            QTimer.singleShot(700, lambda: self._live == "connecting" and self._set_live("listening"))
            self._live_tick.start()
            self._live_level.start()

        def _live_second(self) -> None:
            if self._live in ("off", "error"):
                self._live_tick.stop()
                return
            self._live_t += 1
            step = self.SCRIPT.get(self._live_t)
            if step is not None:
                state, label, cap = step
                self._set_live(state, label)
                if cap is not None:
                    ctx.bridge.caption.emit(*cap)
            left = None
            if self._live_t >= 11:
                left = max(0, 60 - (self._live_t - 11) * 4)  # a quick countdown, for the demo
                if left == 0:
                    self._live_tick.stop()
                    self._live_level.stop()
                    self._set_live("off")
                    return
            ctx.bridge.liveUsage.emit({"seconds": self._live_t, "cost_usd": 0.001 * self._live_t,
                                       "silence_left_s": left})

        def _live_levels(self) -> None:
            import math
            import random

            self._phase += 0.4
            talking = self._live in ("hearing", "speaking")
            v = (0.35 + 0.3 * math.sin(self._phase) + 0.2 * random.random()) if talking else 0.03 * random.random()
            mic, speaker = (v, 0.0) if self._live == "hearing" else (0.0, v)
            ctx.bridge.voiceLevel.emit(max(0.0, mic), max(0.0, speaker))

    return FakeController()


# --------------------------------------------------------------------------- snapshots


def made_up_desktop(width: int, height: int, dpr: float, dark: bool):
    """A busy, colourful stand-in for someone's screen: a blurred colour field,
    a white document on the left and a dark app window on the right."""
    from PIL import Image, ImageDraw, ImageFilter

    pw, ph = max(1, int(width * dpr)), max(1, int(height * dpr))
    im = Image.new("RGB", (pw, ph), (18, 22, 34) if dark else (40, 90, 170))
    d = ImageDraw.Draw(im)
    for cx, cy, r, col in [(0.18, 0.25, 0.42, (255, 120, 60)), (0.72, 0.2, 0.38, (60, 200, 255)),
                           (0.55, 0.85, 0.5, (160, 80, 255)), (0.1, 0.9, 0.3, (40, 220, 140))]:
        d.ellipse([pw * (cx - r / 2), ph * (cy - r), pw * (cx + r / 2), ph * (cy + r)], fill=col)
    im = im.filter(ImageFilter.GaussianBlur(90 * dpr))
    d = ImageDraw.Draw(im)
    line = 24 * dpr
    d.rounded_rectangle([pw * 0.02, ph * 0.05, pw * 0.47, ph * 0.88], int(10 * dpr), fill=(252, 252, 250))
    for i in range(int(ph * 0.78 / line)):
        y = ph * 0.09 + i * line
        d.rectangle([pw * 0.05, y, pw * (0.16 + 0.27 * ((i * 37) % 10) / 10), y + 9 * dpr], fill=(40, 44, 52))
    d.rounded_rectangle([pw * 0.55, ph * 0.22, pw * 0.985, ph * 0.97], int(10 * dpr), fill=(24, 26, 32))
    for i in range(int(ph * 0.7 / (52 * dpr))):
        y = ph * 0.26 + i * 52 * dpr
        d.rounded_rectangle([pw * 0.58, y, pw * (0.74 + 0.03 * (i % 4)), y + 26 * dpr], int(6 * dpr),
                            fill=[(255, 92, 92), (255, 196, 60), (70, 200, 120), (90, 140, 255)][i % 4])
    return im


def composite(widget, dpr: float, dark: bool, *, room: tuple[int, int] = (150, 40)):
    """Render a glass widget (a window or a menu) over a made-up desktop."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QImage, QPainter, QPixmap

    from voxling.ui import widgets as W

    W.settle_layouts(widget)
    w, h = widget.width(), widget.height()
    rw, rh = room
    dw, dh = w + 2 * rw, h + 2 * rh
    desk = made_up_desktop(dw, dh, dpr, dark)
    pane = widget.pane_rect()
    box = (int((rw + pane.x()) * dpr), int((rh + pane.y()) * dpr),
           int((rw + pane.right()) * dpr), int((rh + pane.bottom()) * dpr))
    widget.snap_behind = desk.crop(box)
    try:
        pm = W.render(widget, dpr)
    finally:
        widget.snap_behind = None
    q = QImage(desk.convert("RGBA").tobytes("raw", "BGRA"), desk.width, desk.height, desk.width * 4,
               QImage.Format.Format_ARGB32).copy()
    q.setDevicePixelRatio(dpr)
    out = QPixmap.fromImage(q)
    painter = QPainter(out)
    painter.drawPixmap(QPointF(rw, rh), pm)
    painter.end()
    return out


def snap(out_dir: Path, lang: str = "", themes: tuple[str, ...] = ("light", "dark"),
         scales: tuple[float, ...] = (1.0, 1.25)) -> int:
    """Render every window and the important states, light and dark, at device
    pixel ratios 1.0 and 1.25, each over a made-up desktop. Nothing is shown
    on screen and no real screen is read."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication

    from voxling.ui import motion
    from voxling.ui import shell_glass as SG
    from voxling.ui import widgets as W
    from voxling.ui.history import HistoryWindow
    from voxling.ui.onboarding import Onboarding
    from voxling.ui.panel import Panel
    from voxling.ui.settings import PAGES, SettingsWindow
    from voxling.ui.tray import Tray

    from voxling.ui import i18n

    app = QApplication.instance() or QApplication([])
    if lang:
        i18n.set_language(lang)
    out_dir.mkdir(parents=True, exist_ok=True)
    fake_autostart()
    write_sample_runs()
    motion.set_preference("off")
    count = 0

    def pump() -> None:
        for _ in range(4):
            app.processEvents()

    def save(widget, name: str, theme: str, room: tuple[int, int] = (150, 40)) -> None:
        nonlocal count
        pump()
        dark = theme == "dark"
        for dpr in scales:
            pm = composite(widget, dpr, dark, room=room)
            pm.save(str(out_dir / f"{name}_{theme}_{'1x' if dpr == 1.0 else '125'}.png"))
            count += 1

    running = {"id": "t-1", "title": "Open my Downloads folder and sort by date", "mode": "background",
               "state": "running", "started": time.time() - 12, "summary": "",
               "steps": [{"text": 'Open "Downloads"', "state": "ok", "detail": ""},
                         {"text": 'Click "Sort"', "state": "ok", "detail": ""},
                         {"text": 'Click "Date modified"', "state": "running", "detail": ""},
                         {"text": "Check that the newest file is first", "state": "pending", "detail": ""}]}

    def levels(ctx, speaker: bool = False) -> None:
        for lv in (0.2, 0.55, 0.85, 0.5, 0.7, 0.35, 0.9):
            ctx.bridge.voiceLevel.emit(0.0 if speaker else lv, lv if speaker else 0.0)

    for theme in themes:
        # ---- panel
        ctx = make_context(theme, settled=True)
        panel = Panel(ctx)
        panel.fit_now()
        save(panel, "panel_idle", theme)
        panel.mode_toggle.setChecked(True)
        panel.mode_toggle.fx.force_focus_ring(True)
        panel.fit_now()
        save(panel, "panel_modes_open", theme)
        panel.mode_toggle.fx.force_focus_ring(False)
        panel.mode_toggle.setChecked(False)
        panel.fit_now()

        ctx.bridge.liveState.emit("listening", "")
        ctx.bridge.liveUsage.emit({"seconds": 3, "silence_left_s": None})
        panel.fit_now()
        save(panel, "panel_live_listening", theme)

        ctx.bridge.liveState.emit("hearing", "")
        ctx.bridge.caption.emit("you", "Open my downloads and sort them by date", True)
        ctx.bridge.caption.emit("voxling", "Sure. Opening Downloads and sorting it by date.", True)
        ctx.bridge.caption.emit("you", "and tell me which file is the newest", False)
        levels(ctx)
        ctx.bridge.liveUsage.emit({"seconds": 84, "silence_left_s": None})
        panel.fit_now()
        save(panel, "panel_live_conversation", theme)
        ctx.bridge.liveState.emit("listening", "")
        ctx.bridge.liveMuted.emit(True)
        panel.mute_button.fx.force_focus_ring(True)
        panel.fit_now()
        save(panel, "panel_live_muted", theme)
        panel.mute_button.fx.force_focus_ring(False)
        ctx.bridge.liveMuted.emit(False)
        ctx.bridge.liveState.emit("hearing", "")

        ctx.bridge.liveState.emit("acting", 'Clicking "Date modified"')
        ctx.bridge.caption.emit("you", "and tell me which file is the newest", True)
        ctx.bridge.taskChanged.emit(running)
        panel.fit_now()
        save(panel, "panel_live_working", theme)

        ctx.bridge.liveState.emit("speaking", "")
        ctx.bridge.caption.emit("voxling", "Done. The newest file is report-final.pdf, from this morning.", True)
        levels(ctx, speaker=True)
        done = dict(running, state="done", summary="Done. Downloads is sorted by date, newest first.",
                    steps=[dict(s, state="ok") for s in running["steps"]])
        ctx.bridge.taskChanged.emit(done)
        ctx.bridge.liveUsage.emit({"seconds": 131, "silence_left_s": None})
        panel.fit_now()
        save(panel, "panel_live_speaking_done", theme)

        ctx.bridge.liveState.emit("listening", "")
        panel.clear_task()
        ctx.bridge.liveUsage.emit({"seconds": 178, "silence_left_s": 14})
        panel.fit_now()
        save(panel, "panel_live_ending", theme)

        ctx.bridge.liveState.emit("reconnecting", "")
        panel.fit_now()
        save(panel, "panel_live_reconnecting", theme)

        ctx.bridge.liveState.emit("error", "Voxling could not reach Google. Check your internet connection, "
                                           "then click to try again.")
        panel.fit_now()
        save(panel, "panel_live_error", theme)
        panel.deleteLater()

        ctx = make_context(theme, settled=True)
        panel = Panel(ctx)
        ctx.bridge.liveState.emit("listening", "")
        ctx.bridge.caption.emit("you", ARABIC_CAPTION, True)
        ctx.bridge.caption.emit("voxling", ARABIC_REPLY, True)
        ctx.bridge.caption.emit("you", "and the one from yesterday too", False)
        ctx.bridge.liveUsage.emit({"seconds": 47, "silence_left_s": None})
        panel.fit_now()
        save(panel, "panel_live_arabic", theme)
        panel.deleteLater()

        ctx = make_context(theme, settled=True)
        panel = Panel(ctx)
        failed = dict(running, id="t-2", title="Turn on the night light", state="failed",
                      summary="Voxling could not finish: one step needs the real mouse.",
                      steps=[{"text": 'Open "Settings"', "state": "ok", "detail": ""},
                             {"text": 'Drag the "Night light" slider', "state": "failed",
                              "detail": "This step needs the real mouse."},
                             {"text": "Check that night light is on", "state": "skipped", "detail": ""}])
        ctx.bridge.taskChanged.emit(failed)
        ctx.bridge.notice.emit("error", "A step needed the real mouse.", "Let Voxling use your mouse in Settings > Safety.")
        panel.fit_now()
        save(panel, "panel_failed", theme)
        panel.deleteLater()

        ctx = make_context(theme, settled=True)
        ctx.settings.interaction = "push"
        panel = Panel(ctx)
        ctx.bridge.companionState.emit("listening", "Listening")
        for level in (0.2, 0.5, 0.9, 0.6, 0.75):
            ctx.bridge.micLevel.emit(level)
        ctx.bridge.transcript.emit("open my downloads and", False)
        panel.fit_now()
        save(panel, "panel_push_listening", theme)
        ctx.bridge.companionState.emit("idle", "")
        panel.request_mode("drive")
        panel.set_text("افتح مجلد التنزيلات ورتّبه حسب التاريخ")
        panel.consent_allow.fx.force_focus_ring(True)
        panel.fit_now()
        save(panel, "panel_consent_arabic", theme)
        panel.deleteLater()

        ctx = make_context(theme, with_key=False, settled=True)
        panel = Panel(ctx)
        panel.set_text("Rename every photo in this folder to the date it was taken, then move the ones "
                       "from last summer into a new folder called Summer")
        panel.fit_now()
        save(panel, "panel_needs_key", theme)
        panel.deleteLater()

        # ---- setup
        ctx = make_context(theme, onboarded=False, with_key=False, settled=True)
        ob = Onboarding(ctx)
        save(ob, "setup_1_language", theme)
        ob.go_next()
        save(ob, "setup_2_welcome", theme)
        ob.go_next()
        save(ob, "setup_3_disclosure", theme)
        ob.accept.setChecked(True)
        save(ob, "setup_3_accepted", theme)
        ob.go_next()
        save(ob, "setup_4_key", theme)
        ob.key.edit.setText("good-demo-key")
        ob.key.set_testing(True)
        save(ob, "setup_4_testing", theme)
        ctx.bridge.keyCheckResult.emit(ob.vendor(), True, "It works. Google accepted the key.")
        save(ob, "setup_4_ok", theme)
        ob.key.remove_saved()
        ob.key.edit.setText("wrong")
        ob.key.set_testing(True)
        ctx.bridge.keyCheckResult.emit(ob.vendor(), False, "Google rejected the key.")
        save(ob, "setup_4_failed", theme)
        ob.show_others(True)
        ob.provider.setCurrentIndex(ob.provider.findData("anthropic"))
        save(ob, "setup_4_other_provider", theme)
        ob.use_demo()
        save(ob, "setup_4_demo", theme)
        ob.go_next()
        save(ob, "setup_5_sound", theme)
        ob._on_mic_done("heard", "")
        save(ob, "setup_5_heard", theme)
        ob.go_next()
        save(ob, "setup_6_acting", theme)
        ob.go_next()
        ob.first_things[0].fx.force_focus_ring(True)
        save(ob, "setup_7_ready", theme)
        ob.deleteLater()

        # ---- settings
        ctx = make_context(theme, settled=True)
        ctx.settings.confirmations = False
        ctx.settings.keep_screenshots = True
        win = SettingsWindow(ctx)
        for key, _title in PAGES:
            win.open_page(key)
            save(win, f"settings_{key}", theme)
        win.open_page("models")
        win.key.replace.click()
        win.key.edit.setText("sk-example-not-a-real-key")
        win.key.edit.fx.force_focus_ring(True)
        save(win, "settings_models_replace", theme)
        win.open_page("conversation")
        win.interaction.set_value("push", emit=True)
        win.live_speaker.set_value("speakers", emit=True)
        win.interaction.fx.force_focus_ring(True)
        save(win, "settings_conversation_push", theme)
        win.interaction.fx.force_focus_ring(False)
        win.interaction.set_value("live", emit=True)
        win.live_noise_filter.set_value("strong", emit=True)
        win.live_noise_filter.fx.force_focus_ring(True)
        if win.live_mute_button.isChecked():
            win.live_mute_button.click()
        W.settle_layouts(win)
        area = win.stack.currentWidget()
        top = win.noise_row.mapTo(area.widget(), win.noise_row.rect().topLeft()).y()
        area.verticalScrollBar().setValue(max(0, top - 260))  # the speaker, noise, captions and mute rows
        save(win, "settings_conversation_noise", theme)
        win.deleteLater()

        # ---- history
        ctx = make_context(theme, settled=True)
        hist = HistoryWindow(ctx)
        save(hist, "history", theme)
        hist.list.setCurrentRow(2)
        save(hist, "history_failed_run", theme)
        hist.list.setCurrentRow(4)
        save(hist, "history_arabic_run", theme)
        hist.search.setText("zebra")
        save(hist, "history_no_match", theme)
        hist.deleteLater()
        home = os.environ["VOXLING_HOME"]
        os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-empty-")
        hist = HistoryWindow(make_context(theme, settled=True))
        save(hist, "history_empty", theme)
        hist.deleteLater()
        os.environ["VOXLING_HOME"] = home

        # ---- tray menu, a combo's list, a tooltip
        ctx = make_context(theme, settled=True)
        tray = Tray(ctx)
        W.use_theme(theme)
        tray._build_menu()
        for name, live, muted in (("tray_menu", "off", False), ("tray_menu_live", "hearing", False),
                                  ("tray_menu_muted", "listening", True)):
            tray._on_live(live, "")
            tray._on_muted(muted)
            menu = tray.menu
            menu.ensurePolished()
            menu.resize(menu.sizeHint())
            menu.setActiveAction(tray.live_action)
            save(menu, name, theme, room=(60, 30))
        tray.mode_menu.ensurePolished()
        tray.mode_menu.resize(tray.mode_menu.sizeHint())
        tray.mode_menu.setActiveAction(tray._mode_actions["guide"])
        save(tray.mode_menu, "tray_mode_menu", theme, room=(60, 30))

        combo = W.Combo()
        combo.set_items([(m, W.MODE_LABELS[m]) for m in W.MODE_ORDER], "background")
        combo.resize(260, 40)
        popup = SG.GlassMenu()
        popup.min_pane_width = 254
        for i in range(combo.count()):
            act = popup.addAction(combo.itemText(i))
            act.setCheckable(True)
            act.setChecked(i == combo.currentIndex())
        popup.ensurePolished()
        popup.resize(popup.sizeHint())
        popup.setActiveAction(popup.actions()[2])
        save(popup, "combo_popup", theme, room=(60, 30))

        tip = SG.GlassTip()
        tip.set_text("Start a conversation. Talk freely; it ends after a quiet minute.")
        save(tip, "tooltip", theme, room=(60, 30))

        # ---- every control in every state
        sheet = controls_sheet(theme)
        save(sheet, "controls_states", theme, room=(40, 30))
        sheet.deleteLater()

        for dpr, tag in tuple((d, "1x" if d == 1.0 else "125") for d in scales):
            sizes = (16, 24, 32)
            w = 20 + len(W.TRAY_STATES) * 120
            icons = QPixmap(int(w * dpr), int(110 * dpr))
            icons.setDevicePixelRatio(dpr)
            icons.fill(QColor("#F3F3F3" if theme == "light" else "#1F1F1F"))
            painter = QPainter(icons)
            painter.setPen(QColor("#555555" if theme == "light" else "#BBBBBB"))
            for i, state in enumerate(W.TRAY_STATES):
                x = 20.0 + i * 120
                painter.drawText(QPointF(x, 22), state)
                for size in sizes:
                    pm = QPixmap(int(size * dpr), int(size * dpr))
                    pm.setDevicePixelRatio(dpr)
                    pm.fill(Qt.GlobalColor.transparent)
                    ip = QPainter(pm)
                    W.paint_mark(ip, QRectF(0, 0, size, size), state, 1)
                    ip.end()
                    painter.drawPixmap(QPointF(x, 40), pm)
                    x += size + 10
            painter.end()
            icons.save(str(out_dir / f"tray_icons_{theme}_{tag}.png"))
            count += 1

    print(f"wrote {count} images to {out_dir}")
    return 0


def controls_sheet(theme_name: str):
    """A glass pane with every control in each of its states: rest, hover,
    pressed, keyboard focus, disabled, and busy or error where they apply."""
    from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QWidget

    from voxling.ui import shell_glass as SG
    from voxling.ui import widgets as W

    W.use_theme(theme_name)
    sheet = SG.GlassWindow(level="regular", radius=24, resizable=False)
    grid = QGridLayout(sheet.body)
    grid.setContentsMargins(24, 22, 24, 24)
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(12)
    states = ("Rest", "Hover", "Pressed", "Focus", "Disabled", "Busy or error")
    for c, title in enumerate(states):
        lab = W.label(title, "caption")
        grid.addWidget(lab, 0, c + 1)

    def put(row: int, name: str, make) -> None:
        grid.addWidget(W.label(name, "strong"), row, 0)
        for c, state in enumerate(states):
            w = make(state)
            if w is None:
                continue
            fx = getattr(w, "fx", None)
            if fx is not None:
                if state == "Hover":
                    fx._h.set(1.0)
                elif state == "Pressed":
                    fx._h.set(1.0)
                    fx._p.set(1.0)
                elif state == "Focus":
                    fx.force_focus_ring(True)
            if state == "Disabled":
                w.setEnabled(False)
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.addWidget(w)
            hl.addStretch(1)
            grid.addWidget(holder, row, c + 1)

    def primary(state):
        b = W.button("Allow", "primary")
        if state == "Busy or error":
            b.set_busy(True)
            b.setText("Checking")
        return b

    def secondary(state):
        b = W.button("Replace")
        if state == "Busy or error":
            b.set_error(True)
        return b

    def stop(state):
        return W.button("Stop", "stop") if state != "Busy or error" else None

    def field(state):
        f = W.GlassLineEdit("Kore")
        f.setFixedWidth(130)
        if state == "Busy or error":
            f.set_error(True)
        return f

    def toggle(state):
        return W.Toggle(state in ("Pressed", "Focus", "Busy or error")) if state != "Busy or error" else None

    def segmented(state):
        s = W.Segmented([("a", "On"), ("b", "Off")], "a")
        s.setFixedWidth(130)
        return s if state != "Busy or error" else None

    def check(state):
        c = W.CheckBox("I understand", state in ("Focus",))
        return c if state != "Busy or error" else None

    def combo(state):
        c = W.Combo()
        c.set_items([("a", "Automatic"), ("b", "Speakers")], "a")
        c.setFixedWidth(130)
        return c if state != "Busy or error" else None

    def icon(state):
        return W.IconButton("settings", "Settings", 34) if state != "Busy or error" else None

    def slider(state):
        s = W.Slider(50, 200, 120)
        s.setMinimumWidth(130)
        s.setFixedWidth(130)
        return s if state != "Busy or error" else None

    put(1, "Primary", primary)
    put(2, "Secondary", secondary)
    put(3, "Stop", stop)
    put(4, "Icon", icon)
    put(5, "Field", field)
    put(6, "Choice", combo)
    put(7, "Switch", toggle)
    put(8, "Segments", segmented)
    put(9, "Tick", check)
    put(10, "Slider", slider)
    W.apply_theme(sheet, theme_name)
    sheet.set_pane_size(1000, 640)
    return sheet


# --------------------------------------------------------------------------- interactive demo


def run(args: argparse.Namespace) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from voxling.ui.tray import Tray

    from voxling.ui import i18n

    app = QApplication.instance() or QApplication(sys.argv[:1])
    fake_autostart()
    write_sample_runs()
    ctx = make_context(args.theme, onboarded=not args.first_run, with_key=not args.no_key)
    if args.lang:
        ctx.settings.ui_language = args.lang
    i18n.apply_settings(ctx.settings)
    controller = build_controller(ctx)
    ctx.bridge.quitRequested.connect(app.quit)

    tray = Tray(ctx)
    tray.start()
    which = args.window
    if which == "panel":
        tray.show_panel("orb")
    elif which == "onboarding":
        tray.show_onboarding()
    elif which == "settings":
        tray.show_settings(args.page)
    elif which == "history":
        tray.show_history()
    if args.script:
        # a short scripted tour: a conversation, a task that succeeds, then a notice
        QTimer.singleShot(600, lambda: tray.show_panel("orb"))
        QTimer.singleShot(1200, controller.toggle_live)
        QTimer.singleShot(16000, lambda: controller.submit("Open my Downloads folder and sort by date"))
        QTimer.singleShot(24000, lambda: ctx.bridge.notice.emit(
            "warn", "Google took a long time to answer.", "Try again in a moment, or check Settings > Your key."))
    if args.seconds:
        QTimer.singleShot(int(args.seconds * 1000), ctx.bridge.quitRequested.emit)
    code = app.exec()
    tray.stop()
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m voxling.ui.demo_shell", description=__doc__.split("\n\n")[0])
    parser.add_argument("--snap", metavar="DIR", help="render every window to PNG in DIR, show nothing, exit")
    parser.add_argument("--window", choices=("panel", "onboarding", "settings", "history"), help="open this window")
    parser.add_argument("--page", default="", help="settings page to open with --window settings")
    parser.add_argument("--theme", choices=("system", "light", "dark"), default="system")
    parser.add_argument("--first-run", action="store_true", help="start as a new user (setup opens)")
    parser.add_argument("--no-key", action="store_true", help="start with no saved key")
    parser.add_argument("--script", action="store_true", help="play a short scripted tour")
    parser.add_argument("--seconds", type=float, default=0.0, help="quit by itself after this many seconds")
    parser.add_argument("--lang", default="", help="interface language: en, ar, es, fr, nl, xx (longer) or xx-rtl")
    parser.add_argument("--themes", default="light,dark", help="with --snap: themes to render, comma separated")
    parser.add_argument("--scales", default="1.0,1.25", help="with --snap: device pixel ratios, comma separated")
    args = parser.parse_args(argv)

    # Everything the demo writes goes to a throwaway folder.
    os.environ["VOXLING_HOME"] = tempfile.mkdtemp(prefix="voxling-demo-")
    if args.snap:
        return snap(Path(args.snap), args.lang, tuple(t for t in args.themes.split(",") if t),
                    tuple(float(x) for x in args.scales.split(",") if x))
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
