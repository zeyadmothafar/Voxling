"""CPU time of the glass capture, with nothing shown on screen.

    set QT_QPA_PLATFORM=offscreen
    python -m voxling.bench.glass_cpu panel --seconds 20 --static

Glass panes are offscreen Qt widgets, so no window appears; the real screen grabber reads the
real screen behind where they would be (nothing is kept). Glass is forced to "ambient", the
default ("Let screenshots show Voxling" on). Scenarios:

* ``panel``  the Ask panel open (regular glass) with the orb resting just under it
* ``many``   Settings (thick), the panel and a tray menu open, with the orb resting

``--static`` still grabs the real screen but hands the glass a fixed picture, so the numbers do
not depend on what happens to be moving on the desktop. ``--as-unlocked`` measures as though the
session were unlocked (the glass grabs nothing while it is locked). It prints the process CPU
time per second (Windows counts it in 15.6 ms steps: run 20 s or more) and the grabs per second,
for the first two seconds (opening: the first renders) and for the rest (resting).

Nothing here is used by Voxling itself.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import time


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CPU time of the glass capture (offscreen)")
    parser.add_argument("scenario", choices=["panel", "many", "none"], nargs="?", default="panel")
    parser.add_argument("--seconds", type=float, default=20.0)
    parser.add_argument("--static", action="store_true", help="a fixed picture instead of the real desktop")
    parser.add_argument("--as-unlocked", action="store_true", help="ignore the session's lock state")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        print("needs Windows (the real screen grabber)")
        return 2
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # physical px, as the app is (offscreen Qt does not set it)

    from PIL import Image
    from PySide6.QtCore import QRectF, Qt, QTimer
    from PySide6.QtWidgets import QApplication, QWidget

    from voxling.ui import glass, overlay_win32
    from voxling.ui.overlay_backdrop import CaptureHub

    app = QApplication.instance() or QApplication([])
    glass.capture_mode = lambda w: "ambient"
    grabs = {"n": 0, "px": 0}
    real_grab = overlay_win32.ScreenGrabber.grab

    def counted(self, x, y, w, h):
        grabs["n"] += 1
        grabs["px"] += int(w) * int(h)
        img = real_grab(self, x, y, w, h)
        if args.static and img is not None:
            return Image.new("RGB", img.size, (60, 90, 140))
        return img

    overlay_win32.ScreenGrabber.grab = counted
    shared = None
    try:
        from voxling.ui import glass_hub

        shared = glass_hub.shared()
        if args.as_unlocked:
            glass_hub.screen_locked = lambda: False
    except ImportError:  # an older Voxling, before the shared capture
        pass

    m = glass.shadow_margin()
    panes = []

    def pane(x, y, w, h, radius, level):
        wid = QWidget()
        wid.resize(w + 2 * m, h + 2 * m)
        wid.move(x, y)
        wid.show()
        b = glass.Backdrop(wid, lambda: QRectF(wid.rect()).adjusted(m, m, -m, -m), radius, level)
        panes.append((wid, b))

    if args.scenario in ("panel", "many"):
        pane(1500, 500, 440, 560, 28, "regular")
    if args.scenario == "many":
        pane(200, 150, 900, 640, 22, "thick")
        pane(2200, 900, 260, 300, 28, "regular")
    hub = CaptureHub(None)
    hub.set_ambient(True)
    if args.scenario != "none":
        hub.set_region("orb", (1716.0, 1180.0, 96.0, 96.0), 1.25, 400.0, "thin")  # under the panel

    marks: list[tuple[float, float, int, int]] = []
    c0, t0 = time.process_time(), time.perf_counter()

    def mark() -> None:
        now = time.perf_counter() - t0
        marks.append((now, time.process_time() - c0, grabs["n"], grabs["px"]))
        if now >= args.seconds - 0.01:
            app.quit()

    hub.set_enabled(True)
    for _w, b in panes:
        b.start()
    ticker = QTimer()
    ticker.setTimerType(Qt.TimerType.PreciseTimer)
    ticker.timeout.connect(mark)
    ticker.start(1000)
    app.exec()
    ticker.stop()
    for _w, b in panes:
        b.close()
    hub.set_enabled(False)
    hub.close()

    def rate(a, b):
        dt = b[0] - a[0]
        return (b[1] - a[1]) / dt * 1000, (b[2] - a[2]) / dt, (b[3] - a[3]) / dt / 1e6

    zero = (0.0, 0.0, 0, 0)
    print(f"{args.scenario}{' (static desktop)' if args.static else ''}: {len(panes)} pane(s)"
          f"{' + resting orb' if args.scenario != 'none' else ''}, {marks[-1][0]:.0f} s")
    for name, r in (("0-2 s", rate(zero, marks[1])), ("2 s-end", rate(marks[1], marks[-1])),
                    ("whole", rate(zero, marks[-1]))):
        print(f"  {name:8s} CPU {r[0]:6.1f} ms/s   grabs {r[1]:5.2f}/s   {r[2]:5.2f} Mpx/s")
    if shared is not None:
        print(f"  shared capture: {shared.frames} frames, {shared.grabs} grabs, "
              f"{shared.skipped_covered} covered, {shared.skipped_locked} while locked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
