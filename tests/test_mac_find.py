"""Exercise the native Mac search adapters without using a real screen."""
import os
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from voxling.core.types import Display, Frame
from voxling.mac import find
from voxling.mac.capture import ScreenPermissionDenied

PRIMARY = Display(7, 0, 0, 800, 500, scale=2.0, primary=True)
SECONDARY = Display(8, 800, 0, 600, 500)
PID = os.getpid() + 1000


class _Capture:
    def __init__(self):
        self.captured = []

    def displays(self):
        return [SECONDARY, PRIMARY]

    def grab(self, display, **options):
        self.captured.append(display)
        assert options["max_edge"] > 1280
        return Frame(b"test image", 1600, 1000, display.rect)


@pytest.fixture
def window_stack(monkeypatch):
    rows = []

    def add(pid, bounds, layer=0):
        rows.append({
            "layer": layer, "pid": pid,
            "bounds": dict(zip(("X", "Y", "Width", "Height"), bounds)),
        })

    quartz = SimpleNamespace(
        kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16, kCGNullWindowID=0,
        kCGWindowLayer="layer", kCGWindowAlpha="alpha", kCGWindowBounds="bounds", kCGWindowOwnerPID="pid",
        CGWindowListCopyWindowInfo=lambda options, window: rows if (options, window) == (17, 0) else None,
    )
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    return add


class _Accessibility:
    kAXValueCGPointType = "position"
    kAXValueCGSizeType = "size"
    kAXErrorCannotComplete = -25204

    def __init__(self):
        self.trusted = True
        self.system_hits = {}
        self.apps = []
        self.fetches = []
        self.attributes = {
            PID: {"AXWindows": ["window"]},
            "window": {"AXPosition": (0, 0), "AXSize": (800, 500), "AXChildren": ["button"]},
        }

    def button(self, name, title, point, *, enabled=True, subrole=None):
        self.attributes[name] = {
            "AXRole": "AXButton", "AXTitle": title, "AXPosition": (point[0] - 30, point[1] - 10),
            "AXSize": (60, 20), "AXEnabled": enabled, "actions": ["AXPress"], "AXSubrole": subrole,
        }
        if name not in self.attributes["window"]["AXChildren"]:
            self.attributes["window"]["AXChildren"].append(name)

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        self.apps.append(pid)
        return pid

    def AXUIElementCreateSystemWide(self):
        return "system"

    def AXUIElementSetMessagingTimeout(self, _element, timeout):
        assert 0 < timeout < 1
        return 0

    def AXUIElementCopyAttributeValue(self, element, attribute, output):
        assert output is None
        self.fetches.append((element, attribute))
        value = self.attributes.get(element, {}).get(attribute)
        return (-1, None) if value is None else (0, value)

    def AXUIElementCopyMultipleAttributeValues(self, element, attributes, options, output):
        assert options == 0 and output is None
        return 0, [self.attributes.get(element, {}).get(attribute) for attribute in attributes]

    def AXUIElementCopyAttributeValues(self, element, attribute, offset, limit, output):
        status, children = self.AXUIElementCopyAttributeValue(element, attribute, output)
        return status, children[offset:offset + limit] if children else []

    def AXValueGetValue(self, value, _type, output):
        assert output is None
        return True, value

    def AXUIElementCopyActionNames(self, element, output):
        return self.AXUIElementCopyAttributeValue(element, "actions", output)

    def AXUIElementCopyElementAtPosition(self, app, x, y, output):
        assert output is None
        if app == "system" and (x, y) in self.system_hits:
            return 0, self.system_hits[(x, y)]
        for element, attrs in self.attributes.items():
            if attrs.get("AXRole") != "AXButton":
                continue
            left, top = attrs["AXPosition"]
            width, height = attrs["AXSize"]
            if (x, y) == (left + width / 2, top + height / 2):
                return 0, element
        return -1, None


@pytest.fixture
def accessibility(monkeypatch):
    backend = _Accessibility()
    bridge = SimpleNamespace(autorelease_pool=nullcontext)
    monkeypatch.setattr(find, "_ax_modules", lambda: (backend, bridge, lambda left, right: left == right))
    return backend


def test_ax_search_is_literal_targets_requested_app_and_skips_capture(window_stack, accessibility):
    window_stack(os.getpid(), (0, 0, 800, 500))
    window_stack(PID + 1, SECONDARY.rect)
    window_stack(PID, PRIMARY.rect)
    accessibility.button("button", "Export (PDF)", (590, 42))
    capture = _Capture()

    result = find.find_on_screen("export (pdf)", capture=capture, pid=PID)

    assert result == find.FindResult((590, 42), "Export (PDF)", True, "accessibility", PID)
    assert capture.captured == []
    assert accessibility.apps == [PID]
    assert find.find_on_screen("Export", capture=capture, pid=PID, exact=True) is None
    assert find.find_on_screen("Export (PDF)", capture=capture, pid=os.getpid()) is None


def test_ax_revalidation_requires_hit_and_a_unique_enabled_control(window_stack, accessibility):
    window_stack(PID, PRIMARY.rect)
    accessibility.button("button", "Open", (100, 100))
    accessibility.button("second", "Open", (200, 100))
    capture = _Capture()

    assert not find.find_on_screen("Open", capture=capture, pid=PID, exact=True).actionable
    accessibility.button("second", "Save", (200, 100))
    assert find.find_on_screen("Open", capture=capture, pid=PID, exact=True).actionable
    accessibility.system_hits[(100, 100)] = "obscuring window"
    assert not find.find_on_screen("Open", capture=capture, pid=PID, exact=True).actionable

    accessibility.system_hits.clear()
    accessibility.button("button", "Open", (100, 100), enabled=False)
    assert not find.find_on_screen("Open", capture=capture, pid=PID, exact=True).actionable
    assert capture.captured == []


def test_ax_skips_off_display_and_protected_fields(window_stack, accessibility):
    window_stack(PID, (0, 0, 1200, 500))
    accessibility.button("button", "Find me", (900, 160))
    accessibility.button("secure", "Find me", (100, 160), subrole="AXSecureTextField")

    assert find.find_on_screen("Find me", capture=_Capture(), pid=PID, exact=True) is None
    assert ("secure", "AXValue") not in accessibility.fetches
    assert ("secure", "AXChildren") not in accessibility.fetches


def _opening(cls):
    return SimpleNamespace(alloc=lambda: cls)


def test_vision_uses_primary_display_and_utf16_range(monkeypatch, window_stack, accessibility):
    accessibility.trusted = False
    window_stack(PID, PRIMARY.rect)
    box = SimpleNamespace(boundingBox=lambda: ((0.25, 0.75), (0.1, 0.1)))

    def box_for_range(span, error):
        assert (span, error) == ((3, 6), None)
        return box, None

    candidate = SimpleNamespace(string=lambda: "🖨 Export file", boundingBoxForRange_error_=box_for_range)
    observations = [SimpleNamespace(topCandidates_=lambda count: [candidate] if count == 1 else [])]
    options = []
    request = SimpleNamespace(
        init=lambda: request, results=lambda: observations,
        setRecognitionLevel_=lambda level: options.append(level),
        setUsesLanguageCorrection_=lambda value: options.append(value),
        setAutomaticallyDetectsLanguage_=lambda value: options.append(value),
    )
    handler = SimpleNamespace(
        initWithData_options_=lambda data, opts: handler if data == b"test image" and not opts else None,
        performRequests_error_=lambda requests, error: (requests == [request] and error is None, None),
    )
    bridge = SimpleNamespace(autorelease_pool=nullcontext)
    foundation = SimpleNamespace(NSData=SimpleNamespace(dataWithBytes_length_=lambda data, size: data[:size]))
    vision = SimpleNamespace(
        VNRecognizeTextRequest=_opening(request), VNImageRequestHandler=_opening(handler),
        VNRequestTextRecognitionLevelAccurate="accurate",
    )
    monkeypatch.setattr(find, "_vision_modules", lambda: (foundation, vision, bridge))
    capture = _Capture()

    result = find.find_on_screen("export", capture=capture, pid=PID)

    assert result == find.FindResult((240, 99), "Export", False, "ocr")
    assert options == ["accurate", False, True]
    assert capture.captured == [PRIMARY]


def test_both_permission_denials_get_a_local_error(window_stack, accessibility, monkeypatch):
    accessibility.trusted = False
    window_stack(PID, PRIMARY.rect)
    capture = _Capture()

    def denied(*args, **kwargs):
        raise ScreenPermissionDenied("Screen Recording permission required.")

    monkeypatch.setattr(capture, "grab", denied)
    with pytest.raises(find.FindError, match="Screen Recording.*Accessibility"):
        find.find_on_screen("Open", capture=capture)
