"""The mask on a real Mac's screen: a window, Safari and Chrome, each with a made-up password in a password field.

Only with ``VOXLING_REAL_SCREEN=1``, which GitHub's Mac jobs set: it opens windows, takes pictures of the screen and quits
Safari and Chrome at the end, so not on a Mac somebody is using. The pictures stay in memory, unless ``VOXLING_SCREEN_OUT``
names a folder for those with the bright field. It needs Screen Recording and Accessibility and says so when they are
missing. The numbers it prints (time, places) hold nothing of what is on the screen.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PIL import Image

from voxling.core.access import contains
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


# Every kind of secret field, with where it is; and fields that are none.
_FORM = """<!doctype html><title>Voxling mask page</title><body style="margin:0;background:#fff">
<style>.f{position:absolute;left:40px;width:260px;height:30px;box-sizing:border-box}</style>
<input class=f style="top:20px" type=password value="made-up"><input class=f style="top:60px" aria-label="Password" value="shown">
<input class=f style="top:100px" placeholder="Card number"><label for=pin style="position:absolute;left:340px;top:140px">PIN</label>
<input class=f style="top:140px" id=pin><textarea class=f style="top:180px" aria-label="API key"></textarea>
<div class=f style="top:220px" contenteditable role=textbox aria-label="Verification code">1</div>
<input class=f style="top:260px" list=l aria-label="Security code"><datalist id=l><option>1</datalist>
<iframe class=f style="top:300px;height:60px;border:0" srcdoc="<body style='margin:0'><input type=password value=made-up>"></iframe>
<input class=f style="top:380px" aria-label="Name"><textarea class=f style="top:420px" aria-label="Message"></textarea>"""
_SECRETS = 8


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


def first_read(backend, region, window, seconds=20.0):
    """The first look that could read the window. A browser that has just started does not answer Accessibility for a while
    (Safari on macOS 26, 29 Dec 2026: no windows at all, 2.5 s after its page came). Every look until then has to have
    painted the window over whole; ``test_a_password_never_shows_while_a_browser_starts`` looks at the pictures."""
    end, covered = time.monotonic() + seconds, 0
    while True:
        began = time.monotonic()
        look = backend._mask.look(region)
        here = [w for w in look.windows if w[0] == window.number]
        assert len(here) == 1, "the window is in the look"
        if not here[0][3]:
            print(f"\n  {window.owner}: read in {time.monotonic() - began:.2f} s, after {covered} looks that covered it whole")
            return look
        covered += 1
        if began >= end:
            explain(window)
            pytest.fail(f"no look could read the window in {seconds:.0f} s: it stayed covered whole")
        spin(0.2)


def check(window, size):
    """The password field is covered in a picture of the display and in one of the window, and only that."""
    from voxling.mac import capture, screen_mask

    backend = capture.MacCapture()
    display = backend.displays()[0]
    look = first_read(backend, display.rect, window)
    began = time.monotonic()
    frame = backend.grab(display, max_edge=0, quality=95)
    took = time.monotonic() - began
    print(f"  {window.owner}: picture in {took:.2f} s, display {display.rect} x{display.scale}, "
          f"picture {frame.width}x{frame.height}")
    for number, rect, secret, whole in look.windows:
        print("  this window" if number == window.number else "  another window", rect, "covered whole" if whole else secret)
    print("  on the screen:", [(w.owner, w.layer, w.rect, w.solid) for w in screen_mask._on_screen()])
    here = [w for w in look.windows if w[0] == window.number]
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


_PROGRAMS = {"Google Chrome": "Google Chrome", "Microsoft Edge": "Microsoft Edge", "Firefox": "firefox"}


@contextmanager
def browser_showing(browser, tmp_path, html, *, address="", options=()):
    if not Path("/Applications", f"{browser}.app").exists():
        pytest.skip(f"{browser} is not on this Mac")
    page = tmp_path / "page.html"
    page.write_text(html, encoding="utf-8")
    if browser == "Safari":
        subprocess.run(["open", "-a", browser, str(page)], check=True, timeout=60)
        try:
            yield
        finally:
            subprocess.run(["pkill", "-x", browser], check=False, timeout=20)
        return
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "user.js").write_text("".join(f'user_pref("{name}", {value});\n' for name, value in (
        ("browser.aboutwelcome.enabled", "false"), ("browser.preonboarding.enabled", "false"),
        ("termsofuse.bypassNotification", "true"), ("datareporting.policy.dataSubmissionPolicyBypassNotification", "true"),
        ("browser.shell.checkDefaultBrowser", "false"))), encoding="utf-8")  # Firefox; a dialog of its own hides the page
    options = [*options] + (["-no-remote", "-profile", str(profile)] if browser == "Firefox" else [
        "--no-first-run", "--no-default-browser-check", "--use-mock-keychain", "--password-store=basic", "--disable-sync",
        f"--user-data-dir={profile}"])
    program = Path("/Applications", f"{browser}.app", "Contents", "MacOS", _PROGRAMS[browser])
    running = subprocess.Popen([program, *options, address or page.as_uri()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield running
    finally:
        running.kill()


@pytest.mark.parametrize("browser", ["Safari", *_PROGRAMS])
def test_a_page_in_a_browser(own_window, tmp_path, browser):
    from voxling.mac import capture, screen_mask

    with browser_showing(browser, tmp_path, _PAGE):
        window = wait_for("Voxling mask page")
        if browser == "Firefox":  # it tells wrong places at first: covered whole, always
            backend = capture.MacCapture()
            look = backend._mask.look((0, 0, 9999, 9999))
            assert look.whole(window.number) and window.number not in look.private
            with pytest.raises(capture.SecretsUnknown):
                backend.grab_window(next(r for r in backend.windows() if r.number == window.number))
        else:
            check(window, (266, 42))


_BRIGHT = """<!doctype html><title>Voxling mask page</title><body style="margin:0;background:#fff">
<style>input{position:absolute;left:40px;width:260px;height:60px;border:0;box-sizing:border-box}</style>
<input style="top:60px;background:#0f0" aria-label="Name"><input type="password" style="top:160px;background:#f0f" value="made-up">"""


def _colours(frame):
    """Where the picture has the colour of the ordinary field, and where that of the password field."""
    import numpy as np

    red, green, blue = np.asarray(Image.open(io.BytesIO(frame.jpeg)).convert("RGB"), dtype=int).transpose(2, 0, 1)
    return (green > 170) & (red < 130) & (blue < 130), (red > 170) & (blue > 170) & (green < 130)


def _widest(found):
    """The most of a colour in one row and in one column. A strip of the field is 260 wide or 60 high; an icon is small."""
    return int(found.sum(axis=1).max()), int(found.sum(axis=0).max())


def _keep(frame, name):
    """For the workflow, which keeps them when the job fails. A GitHub Mac's screen shows these made-up pages only."""
    folder = os.environ.get("VOXLING_SCREEN_OUT")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        Path(folder, f"{name}.jpg").write_bytes(frame.jpeg)


@pytest.mark.parametrize("browser", ["Safari", *_PROGRAMS])
def test_a_password_never_shows_while_a_browser_starts(own_window, tmp_path, browser):
    """Pictures from the moment the browser is started until its page has been there for a while. The password field is
    bright: not one picture may show it, whatever the browser had told Accessibility by then. Now and then a picture with
    nothing painted over tells whether the page is there to be seen at all."""
    from voxling.mac import capture, screen_mask

    backend, bare, told, seen = capture.MacCapture(), capture.MacCapture(), [], []
    bare._mask.around = lambda take, place, only=None: (take(), screen_mask.Look((), (), 0.0))
    display = backend.displays()[0]
    with browser_showing(browser, tmp_path, _BRIGHT):
        began, drawn, asked = time.monotonic(), None, 0.0
        while (now := time.monotonic()) - began < 60 and (drawn is None or now - drawn < 6):
            spin(0.02)
            if drawn is None and now - asked > 1.5:
                asked, naked = now, bare.grab(display, max_edge=0, quality=95)
                if _widest(_colours(naked)[1])[0] >= 200:
                    drawn = now
            at = round(time.monotonic() - began, 1)
            try:
                last = backend.grab(display, max_edge=0, quality=95)
            except capture.CaptureError as exc:  # no picture shows nothing
                told.append((at, type(exc).__name__))
                continue
            ordinary, password = _colours(last)
            seen.append((at, ordinary, password))
            told.append((at, _widest(ordinary), _widest(password)))
        _keep(naked, f"{browser}-nothing-painted")
        naked = bare.grab(display, max_edge=0, quality=95)
        _keep(naked, f"{browser}-end-nothing-painted")
        if seen:
            _keep(last, f"{browser}-end")
    field = _colours(naked)[1]
    print(f"\n  {browser}: the page was there after", None if drawn is None else round(drawn - began, 1), "s;",
          "(seconds, widest row and column of the ordinary field, of the password field)", told)
    assert drawn is not None, "its page came"
    rows, columns = (field.sum(axis=1) >= 200).nonzero()[0], (field.sum(axis=0) >= 50).nonzero()[0]
    place = slice(rows[0], rows[-1] + 1), slice(columns[0], columns[-1] + 1)
    print("  the password field, with nothing painted over:", place, int(field[place].sum()))
    assert field[place].sum() > 13000
    assert not [at for at, _, password in seen if password[place].any()], told  # where it is at the end
    assert not [entry for entry in told if len(entry) == 3 and max(entry[2]) >= 40], told  # and wherever it was before
    if browser != "Firefox":  # covered whole, always
        assert any(_widest(ordinary)[0] >= 200 for _, ordinary, _ in seen), "the rest of the page did show"


@pytest.mark.parametrize("address", ["http://vault.example.com/", "http://news.example.com/"])
def test_the_page_of_a_password_site(own_window, tmp_path, address):
    """A made-up site: Chrome is told that every name is this Mac."""
    from voxling.mac import capture, screen_mask

    (tmp_path / "index.html").write_text(_PAGE, encoding="utf-8")
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    options = [f"--host-resolver-rules=MAP * 127.0.0.1:{server.server_port}", "--disable-features=HttpsUpgrades,HttpsFirstBalancedMode"]
    try:
        with browser_showing("Google Chrome", tmp_path, _PAGE, address=address, options=options) as running:
            end = time.monotonic() + 30
            window = None
            while window is None and time.monotonic() < end:
                spin(1)
                window = next((w for w in screen_mask._on_screen() if w.pid == running.pid and w.layer == 0 and w.rect[3] > 300), None)
            spin(4)
            backend = capture.MacCapture()
            look = first_read(backend, backend.displays()[0].rect, window)
            number, rect, secret, whole = next(w for w in look.windows if w[0] == window.number)
            print(f"\n  {address}: window {rect}, covered {'whole' if whole else secret}")
            covers = [r for r in secret if r[2] > rect[2] * 0.9 and r[3] > rect[3] * 0.6]
            assert not whole and bool(covers) is ("vault" in address)
    finally:
        server.shutdown()


@pytest.mark.parametrize("browser", ["Safari", "Google Chrome"])
def test_a_field_behind_a_dialog_of_the_page(own_window, tmp_path, browser):
    """Safari no longer tells about such a field, though it can be seen; Chrome does. The dialog itself stays visible."""
    from voxling.mac import capture

    html = _PAGE + "<div role=dialog aria-modal=true style='position:absolute;left:400px;top:60px;width:300px;height:200px'><button autofocus>Fine</button></div>"
    with browser_showing(browser, tmp_path, html):
        window = wait_for("Voxling mask page")
        backend = capture.MacCapture()
        look = first_read(backend, backend.displays()[0].rect, window)
        number, rect, secret, whole = next(w for w in look.windows if w[0] == window.number)
        print(f"\n  {browser}, field behind a dialog:", rect, secret, whole)
        left, top = secret[0][0], min(r[1] for r in secret)
        if browser == "Safari":  # the page starts where the first covered part does
            assert contains(secret, left + 40 + 100, top + 160 + 15) and not contains(secret, left + 400 + 150, top + 60 + 100)
        assert secret and not whole


@pytest.mark.parametrize("browser", ["Safari", "Google Chrome"])
def test_a_large_page(own_window, tmp_path, browser):
    rows = "".join(f"<tr><td><a href='#{i}'>Message {i}</a></td><td>Someone</td><td>Words {i}</td></tr>" for i in range(700))
    with browser_showing(browser, tmp_path, f"{_PAGE}<table style='position:absolute;top:240px'>{rows}</table>"):
        check(wait_for("Voxling mask page"), (266, 42))


@pytest.mark.parametrize("browser", ["Safari", "Google Chrome", "Microsoft Edge"])
def test_a_browsers_own_search_finds_what_reading_every_control_finds(own_window, tmp_path, browser, monkeypatch):
    from voxling.mac import screen_mask

    with browser_showing(browser, tmp_path, _FORM):
        window = wait_for("Voxling mask page")
        found, awake = {}, set()
        for way in ("search", "every control", "search again"):
            if way == "every control":
                monkeypatch.setattr(screen_mask._Reader, "search", lambda *_: None)
            reader = screen_mask._Reader(screen_mask._ax(), time.monotonic() + 10, awake)
            app = screen_mask._app_of(window)
            reader.open(app, window.pid)
            began = time.monotonic()
            walk = reader.window(app, 0, window.pid)
            found[way] = walk and sorted(walk.secret)
            print(f"\n  {browser}, {way}: {time.monotonic() - began:.3f} s, {screen_mask._MAX_NODES - reader.left} controls", found[way])
            monkeypatch.undo()
        assert found["search"] == found["every control"] == found["search again"]
        assert len(found["search"]) == _SECRETS


def test_safaris_start_page_is_not_taken_for_a_page_that_is_missing(own_window):
    from voxling.mac import capture, screen_mask

    subprocess.run(["open", "-a", "Safari"], check=True, timeout=60)
    try:
        spin(8)
        window = next(w for w in screen_mask._on_screen() if w.owner == "Safari" and w.layer == 0)
        backend = capture.MacCapture()
        for _ in range(3):  # it may not answer the first time
            look = backend._mask.look(backend.displays()[0].rect)
            if not look.whole(window.number):
                break
        print("\n  Safari with no page:", window.title, [w[2:] for w in look.windows if w[0] == window.number])
        assert not look.whole(window.number)
    finally:
        subprocess.run(["pkill", "-x", "Safari"], check=False, timeout=20)
