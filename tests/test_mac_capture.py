"""Exercise the macOS capture adapter without prompting or recording a screen."""
import io
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from PIL import Image

from voxling.core.types import CaptureBackend, Display, Frame
from voxling.mac import capture, screen_mask


class _Configuration:
    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def setWidth_(self, value):
        self.width = value

    def setHeight_(self, value):
        self.height = value

    def setShowsCursor_(self, value):
        self.shows_cursor = value

    def setColorSpaceName_(self, value):
        self.color_space = value

    def setIgnoreShadowsSingleWindow_(self, value):
        self.ignores_shadow = value


class _FakeMac:
    def __init__(self):
        self.allowed = True
        self.requests = 0
        self.content_requests = 0
        self.bounds = {1: ((0, 0), (800, 500)), 2: ((-600, -200), (600, 400))}
        self.scales = {1: 2.0, 2: 1.0}
        self.pointer = (-0.4, -12.8)
        self.screen_ids = [1, 2]
        self.other_app = SimpleNamespace(processID=lambda: os.getpid() + 1)
        self.own_app = SimpleNamespace(processID=os.getpid)
        self.apps = [self.other_app, self.own_app]
        self.filters = []
        self.captures = []
        self.drop_callback = False
        self.revoke_during_capture = False

    def CGPreflightScreenCaptureAccess(self):
        return self.allowed

    def CGRequestScreenCaptureAccess(self):
        self.requests += 1
        return self.allowed

    def CGGetActiveDisplayList(self, _maximum, _ids, _count):
        return 0, tuple(reversed(self.bounds)), len(self.bounds)

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, display_id):
        return self.bounds[display_id]

    def CGDisplayCopyDisplayMode(self, display_id):
        return display_id

    def CGDisplayModeGetWidth(self, mode):
        return self.bounds[mode][1][0]

    def CGDisplayModeGetPixelWidth(self, mode):
        return self.CGDisplayModeGetWidth(mode) * self.scales[mode]

    def CGEventCreate(self, _):
        return object()

    def CGEventGetLocation(self, _):
        return self.pointer

    kCGColorSpaceSRGB = "sRGB"

    @staticmethod
    def CGImageDestinationCreateWithData(data, uti, count, _options):
        assert (uti, count) == ("public.png", 1)
        return data

    @staticmethod
    def CGImageDestinationAddImage(dest, image, _properties):
        png = io.BytesIO()
        image.save(png, "PNG")
        dest.extend(png.getvalue())

    @staticmethod
    def CGImageDestinationFinalize(dest):
        return bool(dest)

    def available_content(self, exclude_desktop, on_screen_only, reply):
        assert (exclude_desktop, on_screen_only) == (False, False)
        self.content_requests += 1
        displays = [SimpleNamespace(displayID=lambda display_id=i: display_id) for i in self.screen_ids]
        reply(SimpleNamespace(displays=lambda: displays, applications=lambda: self.apps), None)

    def filter(self, display, excluded_apps, exceptions):
        display_id = display.displayID()
        self.filters.append((display_id, excluded_apps, exceptions))
        return SimpleNamespace(
            contentRect=lambda: SimpleNamespace(size=self.bounds[display_id][1]),
            pointPixelScale=lambda: self.scales[display_id],
        )

    def screenshot(self, _filter, configuration, reply):
        self.captures.append(configuration)
        if self.drop_callback:
            return
        if self.revoke_during_capture:
            self.allowed = False
        image = Image.new("RGB", (configuration.width, configuration.height), (20, 70, 130))
        threading.Thread(target=reply, args=(image, None), daemon=True).start()


@pytest.fixture
def fake_mac(monkeypatch):
    fake = _FakeMac()
    foundation = SimpleNamespace(CFDataCreateMutable=lambda _allocator, _capacity: bytearray())
    bridge = SimpleNamespace(autorelease_pool=nullcontext)
    kit = SimpleNamespace(
        SCShareableContent=SimpleNamespace(
            getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=fake.available_content,
        ),
        SCContentFilter=SimpleNamespace(alloc=lambda: SimpleNamespace(
            initWithDisplay_excludingApplications_exceptingWindows_=fake.filter,
        )),
        SCStreamConfiguration=_Configuration,
        SCScreenshotManager=SimpleNamespace(captureImageWithFilter_configuration_completionHandler_=fake.screenshot),
    )
    # Nothing to paint over here: test_mac_screen_mask.py has that.
    monkeypatch.setattr(screen_mask.ScreenMask, "look", lambda *_: screen_mask.Look(
        (), ((14, (30, 40, 900, 600), (), False),), 0.0))
    monkeypatch.setattr(capture, "_quartz", lambda: fake)
    monkeypatch.setattr(capture, "_capture_modules", lambda: (foundation, bridge, kit))
    return fake


def test_capture_methods_are_importable_without_mac_frameworks(monkeypatch):
    monkeypatch.setattr(capture, "sys", SimpleNamespace(platform="win32"))
    backend = capture.MacCapture()
    assert isinstance(backend, CaptureBackend)
    assert not capture.screen_allowed()
    assert not capture.request_screen_access()
    with pytest.raises(capture.CaptureError, match="requires macOS"):
        backend.displays()


def test_uses_pointer_display_and_global_points(fake_mac):
    backend = capture.MacCapture()
    assert backend.displays() == [
        Display(1, 0, 0, 800, 500, scale=2.0, primary=True),
        Display(2, -600, -200, 600, 400),
    ]
    assert backend.cursor_pos() == (-1, -13)
    frame = backend.grab(max_edge=300, quality=90)
    assert (frame.display_id, frame.region) == (2, (-600, -200, 600, 400))
    assert (frame.width, frame.height) == (300, 200)
    assert frame.from_screen(-300, 0) == (150, 100)
    assert len(frame.thumb) == Frame.THUMB_W * Frame.THUMB_H
    with Image.open(io.BytesIO(frame.jpeg)) as result:
        assert result.size == (300, 200)
        assert result.format == "JPEG"
    assert fake_mac.filters == [(2, [fake_mac.own_app], [])]
    assert fake_mac.captures[0].shows_cursor is False


def test_retina_uses_backing_pixels_and_refreshes_display_geometry(fake_mac):
    backend = capture.MacCapture()
    primary = backend.displays()[0]
    fake_mac.bounds[1] = ((0, 0), (600, 400))
    frame = backend.grab(primary, max_edge=0)
    assert (frame.width, frame.height) == (1200, 800)
    assert frame.region == (0, 0, 600, 400)
    assert frame.to_screen(1199, 799) == (599, 399)
    frame = backend.grab(primary, max_edge=900)
    assert (frame.width, frame.height) == (900, 600)
    assert frame.seq == 2
    assert frame.t > 0


@pytest.mark.parametrize("screen_ids", [[1], [1, 2]])
def test_fails_closed_when_selected_display_or_app_cannot_be_filtered(fake_mac, screen_ids):
    fake_mac.screen_ids = screen_ids
    fake_mac.apps = [fake_mac.other_app]
    backend = capture.MacCapture()
    with pytest.raises(capture.CaptureError):
        backend.grab()
    assert fake_mac.captures == []


def test_denied_permission_never_requests_or_starts_capture(fake_mac):
    fake_mac.allowed = False
    assert not capture.screen_allowed()
    with pytest.raises(PermissionError):
        capture.MacCapture().grab()
    assert fake_mac.requests == 0
    assert fake_mac.content_requests == 0
    assert fake_mac.captures == []
    assert not capture.request_screen_access()
    assert fake_mac.requests == 1


def test_discards_capture_on_permission_revocation(fake_mac):
    fake_mac.revoke_during_capture = True
    with pytest.raises(capture.ScreenPermissionDenied):
        capture.MacCapture().grab(max_edge=300)
    assert len(fake_mac.captures) == 1


def test_missing_completion_times_out_and_next_capture_works(fake_mac, monkeypatch):
    monkeypatch.setattr(capture, "_CALLBACK_TIMEOUT", 0.05)
    backend = capture.MacCapture()
    fake_mac.drop_callback = True
    with pytest.raises(capture.CaptureError, match="took too long"):
        backend.grab()
    fake_mac.drop_callback = False
    assert backend.grab(max_edge=100).seq == 1


def test_concurrent_grabs_have_distinct_sequence_numbers(fake_mac):
    backend = capture.MacCapture()
    with ThreadPoolExecutor(max_workers=4) as workers:
        frames = list(workers.map(lambda _: backend.grab(max_edge=120), range(4)))
    assert sorted(frame.seq for frame in frames) == [1, 2, 3, 4]


def test_window_snapshot_excludes_self_and_rechecks_user_selection(fake_mac):
    _, _, kit = capture._capture_modules()
    owner = fake_mac.other_app
    owner.applicationName = lambda: "Notes"
    fake_mac.own_app.applicationName = lambda: "Voxling"
    title = ["Note 1"]

    def entry(app):
        return SimpleNamespace(windowID=lambda: 14, windowLayer=lambda: 0, title=lambda: title[0],
                               frame=lambda: ((30, 40), (900, 600)),
                               isOnScreen=lambda: True, owningApplication=lambda: app)

    selected = entry(owner)

    def listing(exclude, onscreen, reply):
        assert exclude and onscreen
        reply(SimpleNamespace(windows=lambda: [entry(fake_mac.own_app), selected]), None)

    def window_filter(window):
        assert window is selected
        return SimpleNamespace(contentRect=lambda: SimpleNamespace(size=(900, 600)), pointPixelScale=lambda: 1)

    kit.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_ = listing
    kit.SCContentFilter.alloc = lambda: SimpleNamespace(initWithDesktopIndependentWindow_=window_filter)
    backend = capture.MacCapture()
    ref, = backend.windows()
    assert ref.number == 14 and ref.pid == owner.processID()
    assert backend.grab_window(ref).width == 900
    title[0] = "Different note"
    with pytest.raises(capture.CaptureError, match="changed"):
        backend.grab_window(ref)
    fake_mac.allowed = False
    with pytest.raises(capture.ScreenPermissionDenied):
        backend.grab_window(ref)
    assert len(fake_mac.captures) == 1 and not fake_mac.filters
