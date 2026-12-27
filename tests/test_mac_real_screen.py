"""The mask on a real Mac's screen: a window, Safari and Chrome, each with a made-up password in a password field.

Only with ``VOXLING_REAL_SCREEN=1``, which GitHub's Mac jobs set: it opens windows, takes pictures of the screen and quits
Safari and Chrome at the end, so not on a Mac somebody is using. The pictures stay in memory. It needs Screen Recording and Accessibility and says so when they are missing. The numbers it
prints (time, places) hold nothing of what is on the screen.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from voxling.core.paint import MASK_RGB

pytestmark = pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("VOXLING_REAL_SCREEN") != "1",
                                reason="opens real windows on a Mac; only with VOXLING_REAL_SCREEN=1")

_OTHER_APP = """
import AppKit as ak
app = ak.NSApplication.sharedApplication()
app.setActivationPolicy_(0)
window = ak.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(((120, 160), (420, 260)), 7, 2, False)
window.setTitle_("Voxling mask test")
label = ak.NSTextField.labelWithString_("Sign in to nothing")
label.setFrame_(((20, 200), (300, 24)))
name = ak.NSTextField.alloc().initWithFrame_(((20, 140), (240, 30)))
name.setStringValue_("A name")
secret = ak.NSSecureTextField.alloc().initWithFrame_(((20, 80), (240, 30)))
secret.setStringValue_("made-up")
for view in (label, name, secret):
    window.contentView().addSubview_(view)
window.makeKeyAndOrderFront_(None)
app.activateIgnoringOtherApps_(True)
app.run()
"""
_PAGE = """<!doctype html><title>Voxling mask page</title><body style="margin:0;background:#fff">
<p style="position:absolute;left:40px;top:20px">An ordinary page</p>
<input style="position:absolute;left:40px;top:80px;width:260px;height:36px" value="A name">
<input type="password" style="position:absolute;left:40px;top:160px;width:260px;height:36px" value="made-up">"""


@pytest.fixture(scope="module")
def own_window():
    """A picture leaves out Voxling's own windows, and is refused when macOS does not list the app at all."""
    from voxling.mac import capture, screen_mask

    missing = [name for name, there in (("Screen Recording", capture.screen_allowed()),
                                        ("Accessibility", screen_mask.accessibility_ready())) if not there]
    if missing:
        pytest.skip(f"this Mac has not allowed {' and '.join(missing)} for the tests")
    import AppKit as ak

    app = ak.NSApplication.sharedApplication()
    app.setActivationPolicy_(0)
    window = ak.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(((700, 60), (200, 100)), 7, 2, False)
    window.setReleasedWhenClosed_(False)
    window.setTitle_("Voxling itself")
    window.orderFrontRegardless()
    spin(1.0)
    yield window
    window.close()


def spin(seconds):
    from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode

    CFRunLoopRunInMode(kCFRunLoopDefaultMode, seconds, False)


def wait_for(title, seconds=40.0):
    from voxling.mac import screen_mask

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        spin(0.5)
        for window in screen_mask._on_screen():
            if window.title.startswith(title):
                spin(2.0)  # it is drawn, and a browser's page is there
                return window
    names = sorted({(w.owner, w.layer) for w in screen_mask._on_screen()})
    pytest.fail(f"no window called {title!r}; on the screen: {names}")


def explain(window):
    """Why a window is covered whole: the parts Accessibility tells about, by role, and where the reading ended."""
    from voxling.mac import screen_mask

    app = screen_mask._app_of(window)
    reader = screen_mask._Reader(screen_mask._ax(), time.monotonic() + 10, set())
    began = time.monotonic()
    reader.open(app, window.pid)
    print(f"  {window.owner}: shows pages {app.pages}, {len(app.tops or ())} windows for Accessibility", [r for _, r in app.tops or ()])
    for top, rect in app.tops or ():
        if not screen_mask._near(rect, window.rect):
            continue
        roles = {}
        real = reader.values

        def values(element, names):
            found = real(element, names)
            if names[0] == "AXRole":
                role = f"{found[0]}" + (f" ({found[1]})" if isinstance(found[1], str) else "")
                roles[role] = roles.get(role, 0) + 1
            return found
        reader.values = values
        try:
            print("  subrole", reader.value(top, "AXSubrole"), "document", str(reader.value(top, "AXDocument"))[:12])
            walk = reader._walk(top, app.pages)
            print("  walked:", walk, f"{time.monotonic() - began:.2f} s")
        except Exception as exc:  # noqa: BLE001 - this only tells what happened
            print("  stopped by", type(exc).__name__, exc, f"after {time.monotonic() - began:.2f} s")
        print("  roles:", roles)


def check(window, size):
    """The password field is covered in a picture of the display and in one of the window, and only that."""
    from voxling.mac import capture, screen_mask

    backend = capture.MacCapture()
    display = backend.displays()[0]
    began = time.monotonic()
    look = backend._mask.look(display.rect)
    read_s = time.monotonic() - began
    began = time.monotonic()
    frame = backend.grab(display, max_edge=0, quality=95)
    took = time.monotonic() - began
    print(f"\n{window.owner}: read in {read_s:.2f} s, picture in {took:.2f} s, display {display.rect} x{display.scale}, "
          f"picture {frame.width}x{frame.height}")
    for number, rect, secret, whole in look.windows:
        print("  this window" if number == window.number else "  another window", rect, "covered whole" if whole else secret)
    print("  on the screen:", [(w.owner, w.layer, w.rect, w.solid) for w in screen_mask._on_screen()])
    here = [w for w in look.windows if w[0] == window.number]
    if not here or here[0][3]:
        explain(window)
    assert here and not here[0][3], "the window could be read"
    assert len(here[0][2]) == 1, "it has one password field"
    x, y, width, height = here[0][2][0]
    assert abs(width - size[0]) <= 12 and abs(height - size[1]) <= 12, (width, height)
    image = Image.open(io.BytesIO(frame.jpeg)).convert("RGB")

    def shade(px, py):
        return image.getpixel(tuple(int(v) for v in frame.from_screen(px, py)))
    inside = [shade(x + width * i / 10, y + height * j / 4) for i in range(1, 10) for j in range(1, 4)]
    assert all(max(abs(a - b) for a, b in zip(c, MASK_RGB)) <= 14 for c in inside), inside[:5]
    above = [shade(x + width * i / 10, y - height) for i in range(1, 10)]  # between the two fields
    assert not all(max(abs(a - b) for a, b in zip(c, MASK_RGB)) <= 14 for c in above), "the rest of the window is there"

    ref = next(r for r in backend.windows() if r.number == window.number)
    alone = backend.grab_window(ref)
    image = Image.open(io.BytesIO(alone.jpeg)).convert("RGB")
    sx, sy = alone.width / window.rect[2], alone.height / window.rect[3]
    colour = image.getpixel((int((x + width / 2 - window.rect[0]) * sx), int((y + height / 2 - window.rect[1]) * sy)))
    print("  the window alone:", f"{alone.width}x{alone.height}", colour)
    assert max(abs(a - b) for a, b in zip(colour, MASK_RGB)) <= 14
    assert took < 3.0  # what live.CAPTURE_S allows


def test_a_window_of_another_app(own_window, monkeypatch):
    from voxling.mac import capture, screen_mask

    other = subprocess.Popen([sys.executable, "-c", _OTHER_APP])
    try:
        window = wait_for("Voxling mask test")
        check(window, (240, 30))
        # The same window, once its app counts as a password manager.
        monkeypatch.setattr(screen_mask, "_MAC_PRIVATE", screen_mask._app_of(window).names)
        backend = capture.MacCapture()
        look = backend._mask.look(backend.displays()[0].rect)
        assert look.whole(window.number) and window.number in look.private
        with pytest.raises(capture.SecretsUnknown):
            backend.grab_window(next(r for r in backend.windows() if r.number == window.number))
    finally:
        other.kill()


@pytest.mark.parametrize("browser", ["Safari", "Google Chrome"])
def test_a_page_in_a_browser(own_window, tmp_path, browser):
    if not Path("/Applications", f"{browser}.app").exists():
        pytest.skip(f"{browser} is not on this Mac")
    page = tmp_path / "page.html"
    page.write_text(_PAGE, encoding="utf-8")
    if browser == "Safari":
        subprocess.run(["open", "-a", browser, str(page)], check=True, timeout=60)
    else:
        subprocess.run(["open", "-na", browser, "--args", "--no-first-run", "--no-default-browser-check",
                        f"--user-data-dir={tmp_path / 'profile'}", page.as_uri()], check=True, timeout=60)
    try:
        check(wait_for("Voxling mask page"), (266, 42))
    finally:
        subprocess.run(["pkill", "-x", browser], check=False, timeout=20)
