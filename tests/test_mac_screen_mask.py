"""What the Mac app paints over in its pictures of the screen, with stand-ins for macOS: the window list, the apps, what
they tell Accessibility, and the screen itself, which is one flat colour here. Nothing is really captured.

What only a real Mac can show is in docs/macos-preview.md (the checklist).
"""
from __future__ import annotations

import ast
import asyncio
import io
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from voxling.core.paint import MASK_RGB
from voxling.core.types import Display
from voxling.mac import capture, find, guide, live, screen_mask, work

SCREEN = (20, 70, 130)
MAIN = Display(1, 0, 0, 800, 500, scale=2.0, primary=True)
LEFT = Display(2, -600, -200, 600, 400)
MAC = Path(screen_mask.__file__).parent
WORD, VAULT, SAFARI, BANK, OTHER = (os.getpid() + n for n in range(1, 6))
NO_VALUE, NO_ANSWER, GONE = -25212, -25204, -25202


class Node:
    """A control as an app describes it to Accessibility."""

    def __init__(self, role, rect=(0, 0, 10, 10), *children, **attributes):
        self.attributes = {"AXRole": role, "AXPosition": rect[:2] if rect else None, "AXSize": rect[2:] if rect else None,
                           "AXChildren": list(children), **attributes}
        self.fails: dict[str, int] = {}


class FakeMac:
    """The window list, the running apps, Accessibility and ScreenCaptureKit of a made-up Mac."""

    kCGWindowListOptionOnScreenOnly, kCGWindowListExcludeDesktopElements, kCGNullWindowID = 1, 16, 0
    kCGWindowNumber, kCGWindowOwnerPID, kCGWindowLayer, kCGWindowAlpha = "number", "pid", "layer", "alpha"
    kCGWindowBounds, kCGWindowOwnerName, kCGWindowName = "bounds", "owner", "title"
    kCGWindowSharingState = "sharing"
    kCGColorSpaceSRGB = "sRGB"
    kAXValueCGPointType, kAXValueCGSizeType, kAXValueAXErrorType = 1, 2, 5

    def __init__(self):
        self.trusted = True
        self.searches = True  # a browser finds the text fields of its page by itself
        self.rows, self.apps, self.trees = [], {}, {}
        self.asked, self.set = [], []
        self.displays = {d.id: d for d in (MAIN, LEFT)}
        self.takes = 0
        self.on_take = lambda: None
        self.extra = 0  # points a picture of one window is wider than the window
        self.app(os.getpid(), "Voxling")

    # ---- setting the scene

    def app(self, pid, name, bundle_id="", file="", path=""):
        url = SimpleNamespace(path=lambda: path or f"/Applications/{file or name}.app")
        program = SimpleNamespace(path=lambda: f"/Applications/{file or name}.app/Contents/MacOS/{file or name}")
        self.apps[pid] = SimpleNamespace(localizedName=lambda: name, bundleIdentifier=lambda: bundle_id,
                                         bundleURL=lambda: url, executableURL=lambda: program)

    def window(self, pid, rect, *controls, layer=0, alpha=1, title="", owner=None, told=True, subrole="AXStandardWindow"):
        """A window behind the ones already there. ``told=False``: Accessibility does not have it."""
        number = 100 + len(self.rows)
        self.rows.append({"number": number, "pid": pid, "layer": layer, "alpha": alpha, "title": title,
                          "owner": owner if owner is not None else self.apps[pid].localizedName(),
                          "bounds": dict(zip(("X", "Y", "Width", "Height"), rect))})
        self.trees.setdefault(pid, Node("AXApplication", AXWindows=[]))
        if told:
            node = Node("AXWindow", rect, *controls, AXSubrole=subrole)
            self.trees[pid].attributes["AXWindows"].append(node)
            return number, node
        return number, None

    # ---- Quartz

    def CGWindowListCopyWindowInfo(self, options, window):
        assert (options, window) == (17, 0)
        return [dict(row) for row in self.rows]

    def CGPreflightScreenCaptureAccess(self):
        return True

    def CGGetActiveDisplayList(self, _maximum, _ids, _count):
        return 0, tuple(self.displays), len(self.displays)

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, i):
        return self.displays[i].rect[:2], self.displays[i].rect[2:]

    def CGDisplayCopyDisplayMode(self, i):
        return i

    def CGDisplayModeGetWidth(self, i):
        return self.displays[i].width

    def CGDisplayModeGetPixelWidth(self, i):
        return self.displays[i].width * self.displays[i].scale

    @staticmethod
    def CGImageDestinationCreateWithData(data, _uti, _count, _options):
        return data

    @staticmethod
    def CGImageDestinationAddImage(dest, image, _properties):
        png = io.BytesIO()
        image.save(png, "PNG")
        dest.extend(png.getvalue())

    @staticmethod
    def CGImageDestinationFinalize(dest):
        return bool(dest)

    # ---- Accessibility

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        return self.trees[pid]

    def AXUIElementSetMessagingTimeout(self, element, seconds):
        assert isinstance(element, Node) and 0 < seconds < 1

    def AXUIElementSetAttributeValue(self, element, name, value):
        self.set.append((name, value))
        return -25205

    def AXUIElementCopyAttributeValue(self, element, name, out):
        self.asked.append((element.attributes.get("AXRole"), element.attributes.get("AXSubrole"), name))
        if name in element.fails:
            return element.fails[name], None
        value = element.attributes.get(name)
        return (NO_VALUE, None) if value is None else (0, value)

    def AXUIElementCopyAttributeValues(self, element, name, offset, limit, out):
        status, value = self.AXUIElementCopyAttributeValue(element, name, out)
        return status, None if status else value[offset:offset + limit]

    def AXUIElementCopyMultipleAttributeValues(self, element, names, options, out):
        assert options == 0
        answers = [self.AXUIElementCopyAttributeValue(element, name, out) for name in names]
        if element.fails.get("AXRole"):
            return element.fails["AXRole"], None
        return 0, [value if not status else ("error", status) for status, value in answers]

    def AXUIElementCopyParameterizedAttributeValue(self, page, name, asked, out):
        assert name == "AXUIElementsForSearchPredicate" and asked["AXResultsLimit"] == -1
        if not self.searches:
            return -25213, None
        wanted = {"AXTextFieldSearchKey": ("AXTextField", "AXTextArea", "AXComboBox"), "AXFrameSearchKey": ("AXWebArea",)}
        found, stack = [], list(page.attributes["AXChildren"])
        while stack:
            node = stack.pop(0)
            if node.attributes["AXRole"] in wanted[asked["AXSearchKey"]]:
                found.append(node)
            stack += node.attributes["AXChildren"]
        return 0, found

    def AXValueGetValue(self, value, kind, out):
        noted = isinstance(value, tuple) and value[:1] == ("error",)
        if kind == self.kAXValueAXErrorType:
            return noted, value[1] if noted else None
        return not noted, None if noted else value

    # ---- ScreenCaptureKit

    def content(self, _exclude, _on_screen, reply):
        apps = [SimpleNamespace(processID=lambda pid=pid: pid, applicationName=self.apps[pid].localizedName)
                for pid in self.apps]
        windows = [SimpleNamespace(
            windowID=lambda row=row: row["number"], windowLayer=lambda row=row: row["layer"], isOnScreen=lambda: True,
            title=lambda row=row: row["title"], frame=lambda row=row: self._frame(row),
            owningApplication=lambda row=row: next(a for a in apps if a.processID() == row["pid"]))
            for row in self.rows]
        displays = [SimpleNamespace(displayID=lambda i=i: i) for i in self.displays]
        reply(SimpleNamespace(displays=lambda: displays, applications=lambda: apps, windows=lambda: windows), None)

    @staticmethod
    def _frame(row):
        b = row["bounds"]
        return (b["X"], b["Y"]), (b["Width"], b["Height"])

    def display_filter(self, display, _apps, _windows):
        shown = self.displays[display.displayID()]
        return SimpleNamespace(contentRect=lambda: SimpleNamespace(size=shown.rect[2:]), pointPixelScale=lambda: shown.scale)

    def window_filter(self, window):
        width, height = window.frame()[1]
        return SimpleNamespace(contentRect=lambda: SimpleNamespace(size=(width + self.extra, height)),
                               pointPixelScale=lambda: 2.0)

    def screenshot(self, _filter, config, reply):
        self.takes += 1
        self.on_take()
        reply(Image.new("RGB", (config.width, config.height), SCREEN), None)


class Config:
    alloc = classmethod(lambda cls: cls())

    def init(self):
        return self

    def __getattr__(self, name):
        assert name.startswith("set") and name.endswith("_")
        field = name[3:-1].lower()
        return lambda value: self.__dict__.__setitem__(field, value)


@pytest.fixture
def mac(monkeypatch):
    mac = FakeMac()
    kit = SimpleNamespace(
        SCShareableContent=SimpleNamespace(
            getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=mac.content),
        SCContentFilter=SimpleNamespace(alloc=lambda: SimpleNamespace(
            initWithDisplay_excludingApplications_exceptingWindows_=mac.display_filter,
            initWithDesktopIndependentWindow_=mac.window_filter)),
        SCStreamConfiguration=Config,
        SCScreenshotManager=SimpleNamespace(captureImageWithFilter_configuration_completionHandler_=mac.screenshot))
    monkeypatch.setitem(sys.modules, "Quartz", mac)
    monkeypatch.setitem(sys.modules, "ApplicationServices", mac)
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSRunningApplication=SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: mac.apps.get(pid))))
    monkeypatch.setattr(capture, "_quartz", lambda: mac)
    monkeypatch.setattr(capture, "_capture_modules", lambda: (
        SimpleNamespace(CFDataCreateMutable=lambda *_: bytearray()), SimpleNamespace(autorelease_pool=nullcontext), kit))
    monkeypatch.setattr(screen_mask, "_WARM_PAUSES", (0, 0))
    monkeypatch.setattr(screen_mask, "_FIRST_PAGE_S", 0)
    monkeypatch.setattr(screen_mask, "_SETTLE_S", 0)
    mac.app(WORD, "Microsoft Word", "com.microsoft.Word")
    mac.app(VAULT, "1Password", "com.1password.1password")
    mac.app(SAFARI, "Safari", "com.apple.Safari")
    mac.app(BANK, "Quicken", "com.quicken.Quicken")
    mac.app(OTHER, "Notes", "com.apple.Notes")
    return mac


def text(words="Hello"):
    return Node("AXGroup", (0, 0, 10, 10), Node("AXStaticText", AXValue=words))


def field(rect, **attributes):
    return Node("AXTextField", rect, AXValue="never read", **attributes)


def password(rect):
    return field(rect, AXSubrole="AXSecureTextField")


def picture(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def near(colour, other):
    return all(abs(a - b) <= 14 for a, b in zip(colour, other))


def covered(frame, x, y):
    """Is this point of the desktop painted over in the picture? It has to be one or the other."""
    colour = picture(frame.jpeg).getpixel(frame.from_screen(x, y))
    hidden = near(colour, MASK_RGB)
    assert hidden or near(colour, SCREEN), colour
    return hidden


def untouched(frame):
    small = picture(frame.jpeg).resize((200, 125))
    return all(near(small.getpixel((x, y)), SCREEN) for x in range(200) for y in range(125))


def grab(display=MAIN, **options):
    return capture.MacCapture().grab(display, **{"max_edge": 0, "quality": 95, **options})


# --------------------------------------------------------------------------- what is painted over


def test_an_ordinary_window_is_untouched(mac):
    mac.window(WORD, (50, 50, 600, 400), text(), field((100, 100, 200, 30), AXTitle="Search"),
               Node("AXTextArea", (60, 150, 500, 250), AXDescription="Document"))
    assert untouched(grab())
    assert mac.takes == 1


def test_a_password_field_is_covered_and_the_rest_is_not(mac):
    mac.window(WORD, (50, 50, 600, 400), text(), Node("AXGroup", (60, 60, 500, 300), password((100, 100, 200, 30))))
    frame = grab()
    assert all(covered(frame, x, y) for x, y in ((100, 100), (299, 129), (200, 115)))
    assert not any(covered(frame, x, y) for x, y in ((90, 115), (311, 115), (200, 90), (200, 141), (400, 300)))


@pytest.mark.parametrize("attributes", [
    {"AXTitle": "PIN"}, {"AXDescription": "كلمة المرور"}, {"AXPlaceholderValue": "Contraseña"}, {"AXHelp": "Mot de passe"},
    {"AXIdentifier": "cardNumberField"}, {"AXDOMIdentifier": "login-password"},
    {"AXTitleUIElement": Node("AXStaticText", AXValue="Wachtwoord")}])
def test_a_field_that_says_it_holds_a_secret_is_covered(mac, attributes):
    mac.window(WORD, (50, 50, 600, 400), text(), field((100, 100, 200, 30), **attributes))
    frame = grab()
    assert covered(frame, 200, 115) and not covered(frame, 200, 200)


def test_what_a_field_holds_is_never_asked_for(mac):
    mac.window(WORD, (50, 50, 600, 400), text(), password((100, 100, 200, 30)), field((100, 200, 200, 30), AXTitle="Name"))
    grab()
    assert ("AXTextField", "AXSecureTextField", "AXRole") in mac.asked
    assert not [a for a in mac.asked if a[2] == "AXValue"]


@pytest.mark.parametrize("name, bundle_id, file", [
    ("1Password", "", ""), ("1Password 7", "com.agilebits.onepassword7", ""), ("Bitwarden", "", ""), ("KeePassXC", "", ""),
    ("كلمات السر", "com.apple.Passwords", "Passwords"), ("Trousseaux d’accès", "", "Keychain Access"), ("Quicken Classic", "", ""),
    ("MoneyMoney", "", ""), ("Ledger Live", "", ""), ("SecurityAgent", "com.apple.SecurityAgent", "SecurityAgent"),
    ("Proton Pass", "", "")])
@pytest.mark.parametrize("layer", [0, 3, 25, 1000])
def test_a_password_manager_or_banking_app_is_covered_whole_in_front(mac, name, bundle_id, file, layer):
    mac.app(VAULT, name, bundle_id, file)
    mac.window(VAULT, (100, 100, 300, 200), text(), layer=layer)
    mac.window(WORD, (0, 0, 800, 500), text())
    frame = grab()
    assert all(covered(frame, x, y) for x, y in ((100, 100), (399, 299), (250, 200)))
    assert not covered(frame, 420, 200) and not covered(frame, 250, 320)


def test_behind_another_window_only_what_shows_of_it_is_covered(mac):
    mac.window(WORD, (50, 50, 300, 300), text())
    mac.window(VAULT, (200, 100, 400, 200), text())
    frame = grab()
    assert covered(frame, 500, 200) and covered(frame, 360, 200)
    assert not covered(frame, 210, 200) and not covered(frame, 300, 200)


def test_round_corners_do_not_show_what_is_behind_them(mac):
    mac.window(WORD, (50, 50, 300, 300), text())
    mac.window(VAULT, (0, 0, 500, 400), text())
    frame = grab()
    assert covered(frame, 55, 55) and covered(frame, 345, 345)
    assert not covered(frame, 200, 55) and not covered(frame, 55, 200)


def test_a_window_accessibility_does_not_know_hides_nothing(mac):
    """Some apps keep an empty, see-through window over everything. Here it is not solid."""
    mac.window(OTHER, (0, 0, 800, 500), text(), alpha=0.4)
    mac.window(VAULT, (200, 100, 400, 200), text())
    assert covered(grab(), 300, 200)


def test_a_password_field_of_a_window_behind_that_was_never_in_front_is_covered(mac):
    mac.window(OTHER, (0, 0, 300, 500), text())
    mac.window(WORD, (200, 50, 500, 400), text(), password((250, 100, 200, 30)))
    frame = grab()
    assert covered(frame, 400, 115) and not covered(frame, 260, 115)


@pytest.mark.parametrize("address, hidden", [
    ("https://www.chase.com/account", True), ("https://vault.bitwarden.com/#/vault", True), ("https://www.paypal.com/", True),
    ("https://mail.google.com/", False), ("https://example.com/", False)])
def test_the_page_of_a_bank_or_password_site_is_covered(mac, address, hidden):
    page = Node("AXWebArea", (0, 80, 800, 420), text(), AXURL=address)
    mac.window(SAFARI, (0, 0, 800, 500), Node("AXToolbar", (0, 0, 800, 80), text()), Node("AXScrollArea", (0, 80, 800, 420), page))
    frame = grab()
    assert covered(frame, 400, 300) is hidden and not covered(frame, 400, 40)


@pytest.mark.parametrize("address, title, hidden", [
    ("chrome-extension://nngceckbapebfimnlniiiahkandclblb/popup/index.html", "", True),
    ("moz-extension://0b1c/popup.html", "Bitwarden", True), ("chrome-extension://abcd/main.html", "Vivaldi", False),
    ("chrome://password-manager/passwords", "", True), ("edge://wallet/passwords", "", True), ("about:logins", "", True),
    ("chrome://settings/", "", False), ("https://example.com/passwords", "Passwords explained", False)])
def test_a_password_manager_inside_a_browser_is_covered(mac, address, title, hidden):
    mac.app(SAFARI, "Google Chrome")
    page = Node("AXWebArea", (0, 80, 800, 420), text(), AXURL=address, AXTitle=title)
    mac.window(SAFARI, (0, 0, 800, 500), Node("AXToolbar", (0, 0, 800, 80), text()), page)
    assert covered(grab(), 400, 300) is hidden


@pytest.mark.parametrize("files", [
    "Contents/Frameworks/Google Chrome Beta Framework.framework/Versions/1/Helpers/Google Chrome Beta Helper (Renderer).app",
    "Contents/Frameworks/Some Chat Helper (Renderer).app", "Contents/Frameworks/Electron Framework.framework",
    "Contents/MacOS/XUL", ""])
def test_a_browser_that_is_on_no_list_is_known_by_its_files(mac, tmp_path, files):
    """Its frame is there, its page is not: the window is covered. With no such file it is an ordinary app."""
    if files:
        (tmp_path / files).mkdir(parents=True)
    mac.app(OTHER, "Some App", "com.example.app", path=str(tmp_path))
    mac.window(OTHER, (100, 100, 300, 200), text())
    assert covered(grab(), 250, 200) is bool(files)


@pytest.mark.parametrize("searches", [True, False])
def test_a_page_is_read_the_same_with_and_without_the_browsers_search(mac, searches):
    mac.searches = searches
    bank = Node("AXWebArea", (400, 100, 300, 80), text(), AXURL="https://www.paypal.com/pay")
    advert = Node("AXWebArea", (400, 200, 300, 250), AXURL="https://ads.example.com/")
    page = Node("AXWebArea", (0, 80, 800, 420), text(), Node("AXGroup", (0, 0, 9, 9), password((100, 100, 200, 30)), bank, advert),
                field((100, 200, 200, 30), AXDescription="Card number"), field((100, 300, 200, 30), AXDescription="Name"),
                AXURL="https://shop.example.com/")
    mac.window(SAFARI, (0, 0, 800, 500), Node("AXToolbar", (0, 0, 800, 80), text()), page)
    frame = grab()
    assert covered(frame, 200, 115) and covered(frame, 200, 215) and covered(frame, 550, 140)
    assert not covered(frame, 200, 315) and not covered(frame, 550, 300) and not covered(frame, 350, 400)


def test_a_frame_that_comes_after_the_first_page_is_waited_for(mac, monkeypatch):
    frame = Node("AXWebArea", (100, 200, 300, 50), password((100, 200, 200, 30)), AXURL="https://login.example.com/")
    page = Node("AXWebArea", (0, 80, 800, 420), text(), AXURL="https://example.com/")
    mac.window(SAFARI, (0, 0, 800, 500), text(), page)
    monkeypatch.setattr(screen_mask.time, "sleep", lambda _: frame in page.attributes["AXChildren"] or
                        page.attributes["AXChildren"].append(frame))
    look = screen_mask.ScreenMask().look(MAIN.rect)
    assert look.windows[0][2:] == (((100, 200, 200, 30),), False)


def test_what_lies_behind_a_dialog_of_the_page_is_covered(mac):
    """Safari then tells about the dialog only."""
    dialog = Node("AXGroup", (300, 200, 200, 150), text(), AXSubrole="AXApplicationDialog")
    mac.window(SAFARI, (0, 0, 800, 500), text(), Node("AXWebArea", (0, 80, 800, 420), dialog, AXURL="https://example.com/"))
    frame = grab()
    assert covered(frame, 100, 200) and covered(frame, 700, 450)
    assert not covered(frame, 400, 275) and not covered(frame, 400, 40)


def test_firefox_is_covered_whole(mac):
    mac.app(OTHER, "Firefox", "org.mozilla.firefox")
    mac.window(OTHER, (100, 100, 300, 200), text(), Node("AXWebArea", (100, 140, 300, 160), text(), AXURL="https://example.com/"))
    assert covered(grab(), 250, 200)


def test_a_site_installed_as_an_app_is_a_browser(mac):
    mac.app(OTHER, "Some Bank", "com.google.Chrome.app.abc", file="app_mode_loader")
    mac.window(OTHER, (100, 100, 300, 200), text())
    assert covered(grab(), 250, 200)


def test_a_see_through_terminal_and_a_window_that_is_in_no_picture_hide_nothing(mac):
    mac.app(OTHER, "Terminal", "com.apple.Terminal")
    mac.window(OTHER, (0, 0, 400, 500), text())
    mac.window(WORD, (400, 0, 400, 500), text())
    mac.rows[-1]["sharing"] = 0
    mac.window(VAULT, (100, 100, 600, 200), text())
    frame = grab()
    assert covered(frame, 200, 200) and covered(frame, 600, 200)


def test_safaris_start_page_is_no_web_page_to_wait_for(mac, monkeypatch):
    monkeypatch.setattr(screen_mask, "_WARM_PAUSES", ("there is no page to wait for",))
    mac.window(SAFARI, (0, 0, 800, 500), text(), Node("AXList", AXIdentifier="StartPageCollectionView"))
    assert untouched(grab())


def test_a_window_an_app_keeps_at_the_height_of_menus_is_read(mac):
    mac.window(WORD, (100, 100, 300, 200), text(), password((120, 150, 200, 30)), layer=101)
    frame = grab()
    assert covered(frame, 200, 165) and not covered(frame, 200, 250)


def test_the_small_pictures_of_stage_manager_are_covered(mac):
    mac.app(OTHER, "WindowManager", "com.apple.WindowManager")
    mac.window(OTHER, (0, 100, 150, 300), told=False)
    mac.window(OTHER, (0, 0, 800, 500), told=False)
    frame = grab()
    assert covered(frame, 75, 200) and not covered(frame, 400, 200)


def test_a_sheet_is_read_inside_its_window(mac):
    sheet = Node("AXSheet", (200, 100, 300, 150), text(), password((220, 150, 200, 30)))
    mac.window(WORD, (200, 100, 300, 150), told=False)
    mac.window(WORD, (50, 50, 600, 400), text(), sheet)
    frame = grab()
    assert covered(frame, 300, 165) and not covered(frame, 300, 220)


def test_the_menu_bar_the_dock_and_an_open_menu_are_left_alone(mac):
    mac.app(OTHER, "Dock", "com.apple.dock")
    mac.window(OTHER, (0, 0, 800, 500), layer=20, told=False)
    mac.window(OTHER, (0, 0, 800, 24), layer=24, told=False, owner="Window Server")
    mac.window(WORD, (700, 0, 30, 24), layer=25, told=False)
    mac.window(WORD, (100, 30, 200, 300), layer=101, told=False)
    mac.window(WORD, (50, 50, 600, 400), text())
    assert untouched(grab())


def test_the_passwords_page_of_system_settings_is_covered(mac):
    mac.app(OTHER, "System Settings", "com.apple.systempreferences")
    mac.window(OTHER, (50, 50, 600, 400), text(), title="Passwords")
    assert covered(grab(), 300, 200)


# --------------------------------------------------------------------------- the safe side


def test_without_accessibility_there_is_no_picture_at_all(mac):
    mac.trusted = False
    mac.window(WORD, (50, 50, 600, 400), text())
    with pytest.raises(capture.SecretsUnknown) as failed:
        grab()
    assert str(failed.value) == screen_mask.PERMISSION and mac.takes == 0


def test_permission_taken_away_while_the_picture_is_taken(mac):
    mac.window(WORD, (50, 50, 600, 400), text())
    mac.on_take = lambda: setattr(mac, "trusted", False)
    with pytest.raises(capture.SecretsUnknown):
        grab()


def test_accessibility_ready_is_no_without_mac_frameworks():
    assert not screen_mask.accessibility_ready() or sys.platform == "darwin"


def _nothing_told(mac):
    mac.window(WORD, (100, 100, 300, 200), told=False)


def _empty(mac):
    mac.window(WORD, (100, 100, 300, 200), Node("AXButton", AXSubrole="AXCloseButton"),
               Node("AXStaticText", AXValue="A game"), Node("AXGroup"))


def _no_answer(mac):
    mac.window(WORD, (100, 100, 300, 200), text())[1].attributes["AXChildren"][0].fails["AXChildren"] = NO_ANSWER


def _app_hangs(mac):
    mac.window(WORD, (100, 100, 300, 200), text())
    mac.trees[WORD].fails["AXWindows"] = NO_ANSWER


def _label_unknown(mac):
    control = field((120, 120, 50, 20))
    control.fails["AXTitle"] = NO_ANSWER
    mac.window(WORD, (100, 100, 300, 200), text(), control)


def _subrole_unknown(mac):
    control = password((120, 120, 50, 20))
    control.fails["AXSubrole"] = NO_ANSWER
    mac.window(WORD, (100, 100, 300, 200), text(), control)


def _field_has_no_place(mac):
    mac.window(WORD, (100, 100, 300, 200), text(), password(None))


def _always_changing(mac):
    mac.window(WORD, (100, 100, 300, 200), text())[1].attributes["AXChildren"][0].fails["AXRole"] = GONE


def _page_not_there(mac):
    mac.window(SAFARI, (100, 100, 300, 200), Node("AXToolbar", (100, 100, 300, 40), text()))


def _page_without_address(mac):
    mac.window(SAFARI, (100, 100, 300, 200), text(), Node("AXWebArea", (100, 140, 300, 160), text()))


def _one_page_of_two_empty(mac):
    ready, empty = (Node("AXWebArea", (x, 140, 210, 160), *kids, AXURL="https://example.com/")
                    for x, kids in ((100, [text()]), (190, [])))
    mac.window(SAFARI, (100, 100, 300, 200), text(), ready, empty)


def _page_empty(mac):
    mac.window(SAFARI, (100, 100, 300, 200), text(), Node("AXWebArea", (100, 140, 300, 160), AXURL="https://example.com/"))


@pytest.mark.parametrize("scene", [_nothing_told, _empty, _no_answer, _app_hangs, _label_unknown, _subrole_unknown,
                                   _field_has_no_place, _always_changing, _page_not_there, _page_empty,
                                   _page_without_address, _one_page_of_two_empty])
def test_a_window_that_cannot_be_checked_is_covered_whole_and_the_others_are_not(mac, scene):
    scene(mac)
    mac.window(OTHER, (0, 0, 800, 500), text())
    frame = grab()
    assert all(covered(frame, x, y) for x, y in ((100, 100), (399, 299), (250, 200)))
    assert not covered(frame, 420, 200) and not covered(frame, 250, 320)


def test_a_window_there_was_no_time_for_is_covered(mac, monkeypatch):
    monkeypatch.setattr(screen_mask, "_MAX_NODES", 12)
    mac.window(WORD, (0, 0, 300, 500), text())
    mac.window(OTHER, (400, 0, 300, 500), *(text() for _ in range(30)))
    frame = grab()
    assert not covered(frame, 100, 200) and covered(frame, 500, 200)


def test_a_page_that_is_built_only_when_asked_for_is_waited_for(mac, monkeypatch):
    page = Node("AXWebArea", (0, 80, 800, 420), text(), password((100, 200, 200, 30)), AXURL="https://example.com/")
    mac.app(SAFARI, "Google Chrome", "com.google.Chrome")
    _, window = mac.window(SAFARI, (0, 0, 800, 500), text())
    monkeypatch.setattr(screen_mask.time, "sleep", lambda _: page in window.attributes["AXChildren"] or
                        window.attributes["AXChildren"].append(page))
    frame = grab()
    assert ("AXManualAccessibility", True) in mac.set
    assert covered(frame, 200, 215) and not covered(frame, 400, 400)


def test_an_unknown_window_over_the_whole_screen_gives_no_picture_and_names_its_app(mac):
    mac.app(OTHER, "Dimmer", "com.example.dimmer")
    mac.window(OTHER, (0, 0, 800, 500), told=False)
    mac.window(WORD, (50, 50, 600, 400), text())
    with pytest.raises(capture.SecretsUnknown, match="could not check the window of Dimmer"):
        grab()


def test_a_note_that_is_no_known_error_counts_as_no_answer(mac, monkeypatch):
    mac.window(WORD, (100, 100, 300, 200), text(), field((120, 120, 50, 20)))
    real = mac.AXValueGetValue
    monkeypatch.setattr(mac, "AXValueGetValue", lambda value, kind, out: real(value, kind, out) if kind != 5 else 1 / 0)
    assert covered(grab(), 250, 250)


# --------------------------------------------------------------------------- moving screens


def test_a_field_that_scrolls_during_the_picture_is_covered_in_a_second_one(mac):
    secret = password((100, 100, 200, 30))
    mac.window(WORD, (50, 50, 600, 400), text(), secret)

    def scroll():
        if mac.takes == 1:
            secret.attributes["AXPosition"] = (100, 300)
    mac.on_take = scroll
    frame = grab()
    assert mac.takes == 2 and covered(frame, 200, 315) and not covered(frame, 200, 115)


def test_a_window_that_never_stands_still_is_covered_whole_wherever_it_was(mac, monkeypatch):
    monkeypatch.setattr(screen_mask, "AGAIN_S", 0)
    _, node = mac.window(WORD, (0, 0, 200, 200), text())
    mac.window(OTHER, (0, 0, 800, 500), text())

    def move():
        mac.rows[0]["bounds"]["X"] = 400
        node.attributes["AXPosition"] = (400, 0)
    mac.on_take = move
    frame = grab()
    assert covered(frame, 100, 100) and covered(frame, 500, 100) and not covered(frame, 300, 100)


def test_the_look_after_one_picture_serves_the_next_one(mac, monkeypatch):
    mac.window(WORD, (50, 50, 600, 400), text())
    looks = []
    real = screen_mask.ScreenMask.look
    monkeypatch.setattr(screen_mask.ScreenMask, "look", lambda self, *a: looks.append(1) or real(self, *a))
    backend = capture.MacCapture()
    backend.grab(MAIN)
    assert len(looks) == 2
    mac.trees[WORD].attributes["AXWindows"][0].attributes["AXChildren"].append(password((100, 100, 200, 30)))
    frame = backend.grab(MAIN, max_edge=0)  # the field came between the two: seen by the look after
    assert covered(frame, 200, 115)


# --------------------------------------------------------------------------- the arithmetic


@pytest.mark.parametrize("max_edge", [0, 1280, 700])
def test_retina_the_same_points_are_covered_at_every_size(mac, max_edge):
    mac.window(WORD, (50, 50, 600, 400), text(), password((101, 99, 203, 31)))
    frame = grab(max_edge=max_edge)
    assert frame.width == (max_edge or 1600) and frame.region == MAIN.rect
    assert all(covered(frame, x, y) for x, y in ((101, 99), (303, 129)))
    assert not any(covered(frame, x, y) for x, y in ((92, 115), (313, 115), (200, 88), (200, 140)))


def test_a_second_screen_left_of_and_above_the_first(mac):
    mac.window(WORD, (-500, -150, 400, 300), text(), password((-450, -100, 150, 25)))
    mac.window(VAULT, (-100, 100, 300, 100), text())  # on both screens
    left, main = grab(LEFT), grab(MAIN)
    assert left.region == LEFT.rect and left.width == 600
    assert covered(left, -400, -90) and not covered(left, -400, -50)
    assert covered(left, -50, 150) and covered(main, 150, 150) and not covered(main, 220, 150)


def test_the_change_picture_is_made_from_the_painted_one(mac):
    mac.window(VAULT, (0, 0, 800, 500), text())
    assert max(grab().thumb) <= 45


# --------------------------------------------------------------------------- one window


def _choose(number):
    backend = capture.MacCapture()
    return backend, next(ref for ref in backend.windows() if ref.number == number)


def test_one_window_has_its_password_field_covered_whatever_lies_in_front(mac):
    mac.window(OTHER, (0, 0, 800, 500), text())
    number, _ = mac.window(WORD, (50, 50, 600, 400), text(), password((100, 100, 200, 30)))
    backend, ref = _choose(number)
    image = picture(backend.grab_window(ref).jpeg)
    assert image.size == (1200, 800)
    assert near(image.getpixel((300, 130)), MASK_RGB) and near(image.getpixel((300, 300)), SCREEN)


@pytest.mark.parametrize("pid, told, reason", [(VAULT, True, screen_mask.PRIVATE_WINDOW), (BANK, True, screen_mask.PRIVATE_WINDOW),
                                               (WORD, False, screen_mask.UNREAD_WINDOW)])
def test_one_window_that_would_be_all_grey_is_refused_with_the_reason(mac, pid, told, reason):
    number, _ = mac.window(pid, (50, 50, 600, 400), text(), told=told)
    backend, ref = _choose(number)
    with pytest.raises(capture.SecretsUnknown) as failed:
        backend.grab_window(ref)
    assert str(failed.value) == reason


def test_one_window_whose_picture_does_not_fit_it_is_refused_when_it_has_a_secret(mac):
    number, node = mac.window(WORD, (50, 50, 600, 400), text(), password((100, 100, 200, 30)))
    mac.extra = 40
    backend, ref = _choose(number)
    with pytest.raises(capture.SecretsUnknown):
        backend.grab_window(ref)
    node.attributes["AXChildren"].pop()
    assert untouched(backend.grab_window(ref))


# --------------------------------------------------------------------------- no way around it


def test_a_frame_for_live_and_a_screenshot_for_a_question_both_pass_the_mask(mac, monkeypatch):
    mac.window(WORD, (50, 50, 600, 400), text(), password((100, 100, 200, 30)))
    sent = []

    class Guide:  # what the voice conversation does with ``capture``: test_mac_live.py
        def __init__(self, capture, **_):
            self.capture = capture

        def stop(self):
            pass

        async def run(self):
            sent.append(self.capture())

    async def ask(_key, _question, frame, **_):
        sent.append(frame)
        return guide.Answer("Here.")
    monkeypatch.setattr(live, "LiveGuide", Guide)
    monkeypatch.setattr(work, "ask", ask)
    for question in (None, "Where is this?"):
        asyncio.run(work.Request("key", question, MAIN, "English")._request())
    assert len(sent) == 2 and all(covered(frame, 200, 115) and not covered(frame, 200, 300) for frame in sent)


def test_the_live_conversation_says_why_there_is_no_picture(mac):
    mac.trusted = False
    said = []

    async def main():
        one = live.LiveGuide("key", lambda *event: said.append(event), lambda: grab())
        one._connected = True
        await one._send_screen(SimpleNamespace(max_fps=1), lambda: grab())
    asyncio.run(main())
    assert said == [("status", f"Screen sharing stopped. Voice can continue. {screen_mask.PERMISSION}")]


def test_the_live_conversation_leaves_out_a_picture_it_cannot_have_and_goes_on(monkeypatch):
    unknown, late = capture.SecretsUnknown("Dimmer covers the screen"), TimeoutError()
    turns = [unknown, unknown, late, late, "picture", late, late, late, "never asked for"]
    said, sent = [], []

    async def look(*_, **__):
        turn = turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return SimpleNamespace(jpeg=b"picture")

    async def send(jpeg):
        sent.append(jpeg)

    async def main():
        one = live.LiveGuide("key", lambda *event: said.append(event), None)
        one._connected = True
        await one._send_screen(SimpleNamespace(max_fps=1, send_frame=send), None)
    monkeypatch.setattr(live, "look", look)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(live.asyncio, "sleep", lambda _: real_sleep(0))
    asyncio.run(main())
    assert sent == [b"picture"] and turns == ["never asked for"]
    assert said == [("status", "Dimmer covers the screen"), ("status", "Screen sharing stopped. Voice can continue.")]


def test_searching_the_screen_reads_the_painted_picture(mac, monkeypatch):
    mac.window(WORD, (50, 50, 600, 400), text(), password((100, 100, 200, 30)))
    monkeypatch.setattr(find, "_ax_search", lambda *_: None)
    read = []
    monkeypatch.setattr(find, "_ocr_search", lambda frame, *_: read.append(frame))
    find.find_on_screen("Invoice")
    assert covered(read[0], 200, 115)
    mac.trusted = False
    with pytest.raises(find.FindError) as failed:
        find.find_on_screen("Invoice")
    assert str(failed.value) == screen_mask.PERMISSION


def test_only_one_function_of_the_mac_app_takes_a_picture_of_the_screen():
    """Every way macOS, Qt and PIL offer to take one, looked for in every file of the Mac app."""
    ways = ("captureImage", "SCStream", "SCScreenshotManager", "CGWindowListCreateImage", "CGDisplayCreateImage",
            "CGDisplayStream", "AVCaptureScreenInput", "screencapture", "grabWindow", "ImageGrab", "mss", "QScreenCapture",
            "QWindowCapture", "CGWindowListCreateImageFromArray")
    found = set()
    for path in MAC.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                name = getattr(node, "attr", None) or getattr(node, "id", None) or (
                    node.name if isinstance(node, ast.alias) else node.value if isinstance(node, ast.Constant) else None)
                if isinstance(name, str) and " " not in name and any(way in name for way in ways):
                    found.add((path.name, function.name, name))
    takes = {(file, function) for file, function, name in found if name.startswith("captureImage")}
    assert takes == {("capture.py", "_snapshot"), ("capture.py", "take")}  # ``take`` is inside ``_snapshot``
    assert {(file, function) for file, function, _ in found} - takes <= {("capture.py", "_capture_modules")}
    source = (MAC / "capture.py").read_text(encoding="utf-8")
    assert source.count("._mask.around(take,") == 1 and source.count("take()") == 1  # its definition: only the mask calls it
    assert source.count("_encode_image(") == 2  # its definition and one call, with the places to paint over
    assert "paint=look.paint" in source


def test_the_words_and_the_paint_are_the_ones_windows_uses():
    from voxling.core import access, paint, secret_fields

    assert screen_mask.looks_secret is secret_fields.looks_secret and capture.blank_image is paint.blank_image
    assert screen_mask.PASSWORD_MANAGERS is access.PASSWORD_MANAGERS and screen_mask.BANKING_APPS is access.BANKING_APPS
    if sys.platform == "win32":
        from voxling.win import capture as windows_capture, uia

        assert uia.looks_secret is secret_fields.looks_secret and windows_capture.blank_image is paint.blank_image
