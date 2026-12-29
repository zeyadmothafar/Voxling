"""Any installed app opens by its name, and nothing but an app that was found in the Mac's own app folders."""
from __future__ import annotations

from pathlib import Path
import plistlib
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from tests import mac_guard
from voxling.mac import apps, jobs, tools
from voxling.mac.actions import MacAction, MacActionError


def bundle(path: Path, bundle_id: str, inside: str = "Contents", **info) -> Path:
    (path / inside).mkdir(parents=True)
    info = {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": "run", **info}
    (path / inside / "Info.plist").write_bytes(plistlib.dumps({k: v for k, v in info.items() if v is not None}))
    return path


def folder(monkeypatch, tmp_path, made: dict) -> None:
    """A Mac with only these apps: "System/TV" is TV in the system's folder, "Apps/..." and "Home/..." are the others."""
    for name, bundle_id in made.items():
        info = bundle_id if isinstance(bundle_id, dict) else {"bundle_id": bundle_id}
        bundle(tmp_path / f"{name}.app", **info)
    monkeypatch.setattr(apps, "_roots", lambda: tuple(tmp_path / each for each in ("System", "Apps", "Home")))
    monkeypatch.setattr(apps, "_seen", None)


@pytest.fixture
def mac(monkeypatch, tmp_path):
    folder(monkeypatch, tmp_path, {
        "System/TV": "com.apple.TV", "System/Music": "com.apple.Music", "System/Calendar": "com.apple.iCal",
        "System/Utilities/Terminal": "com.apple.Terminal",
        "Apps/Spotify": "com.spotify.client", "Apps/Google Chrome": "com.google.Chrome", "Apps/WhatsApp": "net.whatsapp.WhatsApp",
        "Apps/zoom.us": "us.zoom.xos", "Apps/Microsoft Word": "com.microsoft.Word", "Apps/Microsoft Teams": "com.microsoft.teams2",
        "Apps/Visual Studio Code": {"bundle_id": "com.microsoft.VSCode", "CFBundleName": "Code"},
        "Apps/Adobe Photoshop 2025/Adobe Photoshop 2025": "com.adobe.Photoshop",
        "Apps/Adobe Photoshop 2026/Adobe Photoshop 2026": "com.adobe.Photoshop",
        "Apps/YouTube Music": "com.example.ytmusic", "Apps/Café": "com.example.cafe",
        "Apps/Tiny Game": {"bundle_id": "com.example.game", "inside": "WrappedBundle"},
        "Home/Chrome Apps/Agenda": "com.example.agenda",
    })
    return tmp_path


@pytest.mark.parametrize("name, opens", [
    ("TV", "TV"), ("Apple TV", "TV"), ("tv.app", "TV"), ("the TV app", "TV"), ("Apple Music", "Music"), ("Terminal", "Terminal"),
    ("spotify", "Spotify"), ("Chrome", "Google Chrome"), ("Google Chrome", "Google Chrome"), ("Whats App", "WhatsApp"),
    ("Zoom", "zoom.us"), ("Teams", "Microsoft Teams"), ("VS Code", None), ("Code", "Visual Studio Code"),
    ("Microsoft Visual Studio Code", "Visual Studio Code"), ("Adobe Photoshop 2026", "Adobe Photoshop 2026"), ("Cafe", "Café"),
    ("Tiny Game", "Tiny Game"), ("Agenda", "Agenda"),
    # Not here, though part of the name is: another maker's app, or one with more to its name.
    ("Google Calendar", None), ("Microsoft TV", None), ("YouTube", None), ("Netflix", None), ("Studio", None), ("Apple", None),
])
def test_a_name_finds_the_app_it_means(mac, name, opens):
    if opens is None:
        with pytest.raises(apps.NotInstalled, match="No app with that name is installed"):
            apps.find(name)
        return
    app = apps.find(name)
    assert app.value == opens and app.path.startswith(str(mac)) and app.path.endswith(f"{opens}.app")
    assert tools.read("open_app", {"app": name}, "") == app and not tools.needs_yes(app)


@pytest.mark.parametrize("name, action", [
    ("Notes", MacAction.NOTES), ("Word", MacAction.WORD), ("Microsoft Word", MacAction.WORD), ("Calendar", MacAction.CALENDAR),
    ("Finder", MacAction.FINDER), ("الملاحظات", MacAction.NOTES), ("Apple Mail", MacAction.MAIL),
])
def test_the_listed_apps_open_as_before(mac, name, action):
    assert apps.find(name) is action and tools.read("open_app", {"app": name}, "") is action


@pytest.mark.parametrize("name", [
    "/Applications/Spotify.app", "../Spotify", "Apps/Spotify", "..", ".Spotify", "~/Applications/Spotify", "C:\\Spotify", "file:Spotify",
    "https://example.com", "sam@example.com", "Spotify; rm -rf", "Spotify && ls", "Spotify | ls", "$(ls)", "`ls`", "$HOME", "-a Spotify",
    "Spotify*", "Spot?fy", "Spotify > x", "\"Spotify\"", "Spotify\u202e", "Spot\x00ify", "Spotify\x07", "x" * 200, "", "  ", 7, None,
])
def test_a_path_or_a_command_is_refused_and_nothing_runs(mac, monkeypatch, name):
    monkeypatch.setattr(jobs, "open_installed", lambda app: pytest.fail("opened"))
    monkeypatch.setattr(jobs, "perform_action", lambda action: pytest.fail("opened"))
    with pytest.raises(MacActionError):
        tools.read("open_app", {"app": name}, "")
    with pytest.raises(MacActionError):
        tools.read("several_steps", {"steps": [{"do": "open_app", "app": name}, {"do": "open_app", "app": "TV"}]}, "")


def test_two_apps_of_similar_names_are_asked_about(mac):
    with pytest.raises(MacActionError, match="Adobe Photoshop 2025, Adobe Photoshop 2026. Ask the user which"):
        apps.find("Photoshop")
    assert apps.find("Music").bundle_id == "com.apple.Music" and apps.find("YouTube Music").value == "YouTube Music"


def test_a_near_miss_is_offered_and_not_opened(mac):
    with pytest.raises(apps.NotInstalled, match="similar name: Spotify. Ask the user"):
        apps.find("Spotfy")
    with pytest.raises(apps.NotInstalled, match="similar name: Calendar. Ask the user"):
        apps.find("Google Calendar")
    with pytest.raises(apps.NotInstalled) as told:
        apps.find("Netflix")
    assert "similar" not in str(told.value)


def test_nothing_takes_the_place_of_the_macs_own_app(monkeypatch, tmp_path):
    folder(monkeypatch, tmp_path, {
        "System/TV": "com.apple.TV", "Home/TV": "com.example.other", "Home/Helper": {"bundle_id": "com.example.x", "CFBundleName": "TV"},
        "Home/Copy": "com.apple.Notes",
    })
    assert apps.find("TV").path == str(tmp_path / "System" / "TV.app")
    assert apps.find("Copy") is MacAction.NOTES  # that opens the system's Notes, by its fixed place


def test_what_is_no_whole_app_is_not_there(monkeypatch, tmp_path):
    folder(monkeypatch, tmp_path, {"Apps/Fine": "com.example.fine", "Apps/No Id": {"bundle_id": None},
                                   "Apps/No Program": {"bundle_id": "com.example.b", "CFBundleExecutable": None},
                                   "Apps/.Hidden": "com.example.hidden", "Apps/One/Two/Deep": "com.example.deep"})
    (tmp_path / "Apps" / "Broken.app" / "Contents").mkdir(parents=True)
    (tmp_path / "Apps" / "Broken.app" / "Contents" / "Info.plist").write_bytes(b"nothing")
    (tmp_path / "Apps" / "File.app").write_text("x")
    assert [app.value for app in apps.installed()] == ["Fine"]


@pytest.mark.parametrize("text, opens", [
    ("Open Spotify", "Spotify"), ("open the TV app.", "TV"), ("افتح Spotify", "Spotify"), ("ouvre Chrome", "Google Chrome"),
    ("open Netflix", None), ("open Photoshop", None), ("open the door", None), ("Spotify", None), ("how do I open Spotify", None),
    ("open Spotify and play jazz", None), ("open /Applications/Spotify.app", None),
])
def test_a_typed_open_works_without_a_model_only_when_it_is_clear(mac, text, opens):
    found = jobs.match_local(text)
    assert (found and found.value) == opens


def test_an_installed_app_can_be_a_step(mac, monkeypatch):
    opened = []
    monkeypatch.setattr(jobs, "open_installed", lambda app: opened.append(app.value) or "macOS took the request.")
    monkeypatch.setattr(jobs, "is_open", lambda app: app.value == "TV")
    typed = jobs.match_local("open TV then open Spotify")
    asked = tools.read("several_steps", {"steps": [{"do": "open_app", "app": "Apple TV"}, {"do": "open_app", "app": "Spotify"}]}, "")
    assert typed == asked and tools.needs_yes(asked)
    results = tools.run_steps(asked, lambda: False)
    assert opened == ["TV", "Spotify"] and [each.verified for each in results] == [True, False]


@pytest.fixture
def native(monkeypatch):
    opened = []
    workspace = SimpleNamespace(openURL_=lambda url: opened.append(url) or True)
    app_kit, foundation = ModuleType("AppKit"), ModuleType("Foundation")
    app_kit.NSWorkspace = SimpleNamespace(sharedWorkspace=lambda: workspace)
    app_kit.NSRunningApplication = SimpleNamespace(runningApplicationsWithBundleIdentifier_=lambda each: [
        SimpleNamespace(isFinishedLaunching=lambda: True, isTerminated=lambda: False)] if each == "com.apple.TV" else [])
    foundation.NSURL = SimpleNamespace(fileURLWithPath_=lambda path: ("file", path))
    monkeypatch.setitem(sys.modules, "AppKit", app_kit)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    return opened


def test_it_opens_the_bundle_that_was_found(mac, native):
    result = jobs.run_step(apps.find("Apple TV"))
    assert result.text == "TV is open." and result.verified
    assert native == [("file", str(mac / "System" / "TV.app"))]


def test_a_bundle_that_was_swapped_or_removed_is_not_opened(mac, native):
    app = apps.find("Spotify")
    (Path(app.path) / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.example.another", "CFBundleExecutable": "run", "more": "x" * 50}))
    result = jobs.run_step(app)
    assert not result.ok and "unavailable" in result.text and native == []


@pytest.mark.parametrize("name", [
    "Terminal", "Script Editor", "Automator", "Shortcuts", "Keychain Access", "Disk Utility", "System Settings", "Activity Monitor"])
def test_the_macs_own_tools_open_at_once(monkeypatch, tmp_path, name):
    """Opening one shows its window and does nothing: no tool types into it, and nothing but the app itself is handed over."""
    folder(monkeypatch, tmp_path, {f"System/Utilities/{name}": "com.apple." + name.replace(" ", "")})
    assert tools.read("open_app", {"app": name}, "").value == name
    assert not tools.needs_yes(apps.find(name))


@pytest.mark.parametrize("name, made, inside", [
    ("Shut Down", {"CFBundleExecutable": "applet"}, None), ("Sort Files", {"CFBundleExecutable": "droplet"}, None),
    ("Empty Folder", {"CFBundleExecutable": "Automator Application Stub"}, None),
    ("Rename", {}, ("Contents/document.wflow", b"x")), ("Tidy Up", {}, ("Contents/Resources/Scripts/main.scpt", b"x")),
    ("Backup", {}, ("Contents/MacOS/run", b"#!/bin/sh\n")), ("Uninstall Example", {}, None), ("Example Installer", {}, None),
    ("Migration Assistant", {"bundle_id": "com.apple.MigrateAssistant"}, None),
])
def test_an_app_that_works_as_soon_as_it_opens_is_asked_about(monkeypatch, tmp_path, name, made, inside):
    folder(monkeypatch, tmp_path, {f"Apps/{name}": {"bundle_id": "com.example.x", **made}})
    if inside is not None:
        path = tmp_path / "Apps" / f"{name}.app" / inside[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(inside[1])
        apps._read.cache_clear()
    app = tools.read("open_app", {"app": name}, f"open {name}")
    assert app.value == name and tools.needs_yes(app, f"open {name}")


def test_a_compiled_program_is_no_script(monkeypatch, tmp_path):
    folder(monkeypatch, tmp_path, {"Apps/Installed Fonts Viewer": "com.example.f", "Apps/Notebook": "com.example.n"})
    program = tmp_path / "Apps" / "Notebook.app" / "Contents" / "MacOS" / "run"
    program.parent.mkdir()
    program.write_bytes(b"\xcf\xfa\xed\xfe")
    assert not tools.needs_yes(apps.find("Notebook")) and not tools.needs_yes(apps.find("Installed Fonts Viewer"))


# --------------------------------------------------------------------------- the guard of the tests themselves


def test_these_tests_see_no_app_of_the_machine_they_run_on():
    assert apps.installed() == () and not any(root.exists() for root in apps._roots())


def test_nothing_is_opened_on_the_machine_the_tests_run_on(monkeypatch, tmp_path):
    """The real part of a Mac is played here, so the guard is proved on every system."""
    opened, tried = [], []
    space = SimpleNamespace(openURL_=opened.append, frontmostApplication=lambda: "Finder")
    kit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: space), NSScreen="screen")
    monkeypatch.setattr(mac_guard, "appkit", lambda: kit)
    mac_guard.shut(monkeypatch, tmp_path, tried)
    from AppKit import NSScreen, NSWorkspace

    assert NSScreen == "screen" and NSWorkspace.sharedWorkspace().frontmostApplication() == "Finder"
    for opening in (lambda: NSWorkspace.sharedWorkspace().openURL_("x"), lambda: subprocess.run(["/usr/bin/open", "x"]),
                    lambda: subprocess.run(["/usr/bin/osascript", "-e", "beep"])):
        with pytest.raises(mac_guard.Refused):
            opening()
    assert len(tried) == 3 and not opened
