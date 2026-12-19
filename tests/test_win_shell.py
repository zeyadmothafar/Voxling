"""Tests for voxling.win.shell.

Nothing is launched and no window of the user's is activated: launching is
replaced for the whole module, and the live tests only read window state or
use a small non-activating test window owned by this process.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
from ctypes import wintypes

import pytest

from voxling.core.types import ShellBackend, WindowInfo
from voxling.win import shell as sh
from voxling.win.shell import (
    AppEntry,
    AppIndex,
    WindowsShell,
    app_query,
    classify_target,
    clean_target,
    looks_like_path,
    match_app,
    score_name,
)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


@pytest.fixture(autouse=True)
def never_launch(monkeypatch):
    """Safety net: any attempt to really open or activate something fails the test."""
    launched: list[tuple[str, str, bool]] = []

    def fake_launch(self, kind, value, activate):
        launched.append((kind, value, activate))

    def no_activate(self, hwnd):
        raise AssertionError("tests must not activate windows")

    monkeypatch.setattr(WindowsShell, "_launch", fake_launch)
    monkeypatch.setattr(WindowsShell, "activate", no_activate)
    return launched


class FakeShell(WindowsShell):
    """A shell whose view of the PC is scripted: no registry, no disk scan, no COM."""

    def __init__(self, exes: dict[str, str] | None = None, app_paths: dict[str, str] | None = None,
                 apps: list[AppEntry] | None = None):
        super().__init__(warm_index=False)
        self.exes = {k.lower(): v for k, v in (exes or {}).items()}
        self.app_paths = {k.lower(): v for k, v in (app_paths or {}).items()}
        self.apps = list(apps or [])

    def _find_exe(self, exe):
        return self.exes.get(exe.lower()) or self.app_paths.get(exe.lower())

    def _app_path(self, exe):
        return self.app_paths.get(exe.lower())

    def _find_app(self, name):
        return match_app(name, self.apps)


E = AppEntry


# --------------------------------------------------------------------------- pure helpers


def test_clean_target():
    assert clean_target('  "Notepad"  ') == "Notepad"
    assert clean_target("'calc'") == "calc"
    assert clean_target(None) == "" and clean_target("") == ""  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("https://example.com/a?b=1", ("url", "https://example.com/a?b=1")),
        ("http://localhost:8000", ("url", "http://localhost:8000")),
        ("example.com", ("url", "https://example.com")),
        ("www.wikipedia.org/wiki/Cat", ("url", "https://www.wikipedia.org/wiki/Cat")),
        ("localhost:3000", ("url", "http://localhost:3000")),
        ("ms-settings:display", ("uri", "ms-settings:display")),
        ("ms-settings:", ("uri", "ms-settings:")),
        ("mailto:someone@example.com", ("uri", "mailto:someone@example.com")),
    ],
)
def test_classify_urls_and_uris(text, expected):
    hit = classify_target(text)
    assert hit is not None and hit[:2] == expected


@pytest.mark.parametrize(
    "text",
    ["notepad", "notepad.exe", "report.docx", "C:\\Windows", "c:/temp/x.txt", "\\\\server\\share", "vs code",
     "note: buy milk", "task manager", "", "readme.md", "3.14"],
)
def test_classify_leaves_names_and_paths_alone(text):
    assert classify_target(text) is None


def test_looks_like_path():
    for p in ("C:\\x", "c:/x", "\\\\srv\\s", "~\\docs", ".\\a", "..\\a", "%TEMP%\\x", "folder\\file.txt"):
        assert looks_like_path(p), p
    for p in ("notepad", "vs code", "snip & sketch"):
        assert not looks_like_path(p), p


def test_app_query_strips_filler_words():
    assert app_query("Open the Calculator app") == "calculator"
    assert app_query("notepad.exe") == "notepad"
    assert app_query("  VS   Code ") == "vs code"
    assert app_query("Snip & Sketch") == "snip sketch"
    assert app_query("the app") == "app"  # never strips everything


def toks(s: str):
    return sh._tokens(s)


def test_score_name_ordering():
    assert score_name(toks("word"), toks("Word")) == 100
    assert score_name(toks("visual studio"), toks("Visual Studio 2022")) == 96  # version numbers are ignored
    assert score_name(toks("vscode"), toks("VS Code")) == 94
    assert score_name(toks("power point"), toks("PowerPoint")) == 94
    assert score_name(toks("visual studio"), toks("Visual Studio Code")) == 86
    assert score_name(toks("chrome"), toks("Google Chrome")) == 82
    assert score_name(toks("word"), toks("WordPad")) == 0  # not a whole-word match
    assert score_name(toks("paint"), toks("Paint 3D")) == 86  # "3D" is part of the name, not a version
    assert score_name(toks("spotfy"), toks("Spotify")) == 72  # a typo
    assert score_name(toks("cat"), toks("Chat")) == 0  # too short to guess
    assert score_name(toks("music"), toks("Completely Different")) == 0
    assert score_name((), toks("x")) == 0


def test_match_app_prefers_the_closest_name():
    apps = [
        E("Visual Studio Code", "shortcut", "code.lnk"),
        E("Visual Studio 2022", "shortcut", "vs.lnk"),
        E("Visual Studio Installer", "shortcut", "vsi.lnk"),
        E("Word", "shortcut", "word.lnk"),
        E("WordPad", "shortcut", "wordpad.lnk"),
        E("Google Chrome", "shortcut", "chrome.lnk"),
        E("Spotify", "aumid", "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"),
    ]
    assert match_app("visual studio code", apps).value == "code.lnk"
    assert match_app("visual studio", apps).value == "vs.lnk"
    assert match_app("word", apps).value == "word.lnk"
    assert match_app("wordpad", apps).value == "wordpad.lnk"
    assert match_app("chrome", apps).value == "chrome.lnk"
    assert match_app("spotify", apps).kind == "aumid"
    assert match_app("Spotfy", apps).name == "Spotify"
    assert match_app("photoshop", apps) is None
    assert match_app("", apps) is None


def test_match_app_is_conservative_when_ambiguous():
    apps = [E("Android Studio", "shortcut", "a.lnk"), E("OBS Studio", "shortcut", "o.lnk")]
    assert match_app("studio", apps) is None  # two different apps fit equally: do not guess
    assert match_app("obs studio", apps).value == "o.lnk"
    assert match_app("obs", apps).value == "o.lnk"


def test_match_app_skips_uninstallers_and_docs():
    apps = [
        E("Uninstall Blender", "shortcut", "u.lnk"),
        E("Blender Manual", "shortcut", "m.lnk"),
        E("Blender", "shortcut", "b.lnk"),
    ]
    assert match_app("blender", apps).value == "b.lnk"
    assert match_app("blender", apps[:2]) is None
    assert match_app("blender manual", apps).value == "m.lnk"  # unless that is what was asked for


def test_match_app_same_app_listed_twice_is_not_ambiguous():
    apps = [E("Google Chrome", "shortcut", "chrome.lnk"), E("Google Chrome", "aumid", "Chrome")]
    assert match_app("chrome", apps).value == "chrome.lnk"  # the Start Menu shortcut comes first


# --------------------------------------------------------------------------- resolve (scripted PC)


def test_resolve_urls_and_paths(tmp_path):
    s = FakeShell()
    assert s.resolve("https://example.com") == ("url", "https://example.com", "https://example.com")
    assert s.resolve("ms-settings:bluetooth") == ("uri", "ms-settings:bluetooth", "ms-settings:bluetooth")
    f = tmp_path / "notes.txt"
    f.write_text("x")
    assert s.resolve(str(f)) == ("path", str(f), "notes.txt")
    assert s.resolve(f'"{f}"') == ("path", str(f), "notes.txt")
    assert s.resolve(str(tmp_path)) == ("path", str(tmp_path), tmp_path.name)
    assert s.resolve(str(tmp_path / "missing.txt")) is None
    assert s.resolve("") is None and s.resolve("   ") is None


def test_resolve_never_treats_a_bare_name_as_a_relative_file(tmp_path, monkeypatch):
    (tmp_path / "notes").write_text("x")
    monkeypatch.chdir(tmp_path)
    assert FakeShell().resolve("notes") is None


def test_resolve_well_known_aliases_in_order():
    s = FakeShell(exes={"notepad.exe": r"C:\Windows\System32\notepad.exe", "calc.exe": r"C:\Windows\System32\calc.exe"})
    assert s.resolve("notepad") == ("exe", r"C:\Windows\System32\notepad.exe", "Notepad")
    assert s.resolve("Notepad.exe") == ("exe", r"C:\Windows\System32\notepad.exe", "Notepad")
    assert s.resolve("calc") == ("exe", r"C:\Windows\System32\calc.exe", "Calculator")
    assert s.resolve("the calculator app") == ("exe", r"C:\Windows\System32\calc.exe", "Calculator")
    assert s.resolve("settings") == ("uri", "ms-settings:", "Settings")
    assert s.resolve("Settings") == ("uri", "ms-settings:", "Settings")


def test_resolve_alias_falls_through_to_the_app_index():
    # Windows 11: no SnippingTool.exe on disk, but the Store app is installed.
    apps = [E("Snipping Tool", "aumid", "Microsoft.ScreenSketch_8wekyb3d8bbwe!App"),
            E("Visual Studio Code", "shortcut", r"C:\sm\Visual Studio Code.lnk"),
            E("Visual Studio Code - Insiders", "shortcut", r"C:\sm\insiders.lnk")]
    s = FakeShell(apps=apps)
    assert s.resolve("snipping tool") == ("aumid", "Microsoft.ScreenSketch_8wekyb3d8bbwe!App", "Snipping Tool")
    assert s.resolve("vs code") == ("shortcut", r"C:\sm\Visual Studio Code.lnk", "Visual Studio Code")
    assert s.resolve("vscode") == ("shortcut", r"C:\sm\Visual Studio Code.lnk", "Visual Studio Code")
    # Nothing installed at all: the last candidate for the snipping tool is a URI that always exists.
    assert FakeShell().resolve("snipping tool") == ("uri", "ms-screenclip:", "Snipping Tool")
    # Chrome is not installed anywhere: no guess.
    assert FakeShell().resolve("chrome") is None


def test_resolve_order_alias_then_app_paths_then_index():
    apps = [E("Blender", "shortcut", r"C:\sm\Blender.lnk"), E("Krita", "aumid", "Krita!App")]
    s = FakeShell(app_paths={"blender.exe": r"C:\Program Files\Blender\blender.exe"}, apps=apps)
    assert s.resolve("blender") == ("exe", r"C:\Program Files\Blender\blender.exe", "Blender")  # App Paths first
    assert s.resolve("krita") == ("aumid", "Krita!App", "Krita")
    assert s.resolve("nonexistent thing") is None


def test_resolve_does_not_run_system_tools_by_bare_name():
    # logoff.exe and shutdown.exe live in System32, but they are not apps: only
    # the well-known table may look there.
    s = FakeShell(exes={"logoff.exe": r"C:\Windows\System32\logoff.exe", "shutdown.exe": r"C:\Windows\System32\shutdown.exe"})
    assert s.resolve("logoff") is None
    assert s.resolve("shutdown") is None


@windows_only
def test_resolve_known_folders():
    s = FakeShell()
    for name, display in (("downloads", "Downloads"), ("Documents", "Documents"), ("desktop", "Desktop"),
                          ("pictures", "Pictures"), ("music", "Music"), ("videos", "Videos")):
        kind, path, shown = s.resolve(name)
        assert kind == "folder" and os.path.isdir(path) and shown == display
    assert s.resolve("the downloads folder")[1] == s.resolve("downloads")[1]
    assert s.resolve("my documents")[2] == "Documents"
    home = s.resolve("home")
    assert home[0] == "folder" and os.path.samefile(home[1], os.path.expanduser("~"))


# --------------------------------------------------------------------------- open (launching replaced)


def test_open_reports_what_it_opened(never_launch):
    s = FakeShell(exes={"notepad.exe": r"C:\Windows\System32\notepad.exe"})
    result = s.open("notepad")
    assert (result.ok, result.via, result.detail, result.error) == (True, "shell", "Opened Notepad", "")
    assert never_launch == [("exe", r"C:\Windows\System32\notepad.exe", True)]
    s.open("https://example.com", activate=False)
    assert never_launch[-1] == ("url", "https://example.com", False)


def test_open_unknown_app(never_launch):
    result = FakeShell().open("Foo")
    assert result.ok is False and result.error == "no_target"
    assert result.detail == 'Could not find an app called "Foo"'
    assert never_launch == []
    missing = FakeShell().open(r"C:\definitely\not\here.txt")
    assert missing.error == "no_target" and "file or folder" in missing.detail
    assert FakeShell().open("").error == "no_target"


@pytest.mark.parametrize("winerror, code", [(2, "no_target"), (3, "no_target"), (1223, "cancelled"), (1155, "failed"), (5, "failed")])
def test_open_maps_launch_failures(monkeypatch, winerror, code):
    def failing(self, kind, value, activate):
        raise OSError(0, "it did not work", None, winerror)

    monkeypatch.setattr(WindowsShell, "_launch", failing)
    s = FakeShell(exes={"notepad.exe": r"C:\Windows\System32\notepad.exe"})
    result = s.open("notepad")
    assert result.ok is False and result.error == code and "Notepad" in result.detail


def test_shell_satisfies_the_protocol():
    s = WindowsShell(warm_index=False)
    assert isinstance(s, ShellBackend)
    s.register_own_window(1234)
    s.register_own_window(0)  # ignored
    assert s._own == {1234}
    s.unregister_own_window(1234)
    assert s._own == set()
    assert sh.exclude_from_capture(0) is False


# --------------------------------------------------------------------------- app index


def test_app_index_scans_once_off_thread_and_caches(monkeypatch):
    scans: list[str] = []

    def fake_start_menu():
        scans.append(threading.current_thread().name)
        return [E("Blender", "shortcut", "b.lnk")]

    monkeypatch.setattr(sh, "_start_menu_entries", fake_start_menu)
    monkeypatch.setattr(sh, "_apps_folder_entries", lambda: [E("Krita", "aumid", "Krita!App")])

    class NoCom:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(sh, "_Com", NoCom)
    index = AppIndex()
    assert index.age() == float("inf")
    assert index.find("blender").value == "b.lnk"
    assert index.find("krita").kind == "aumid"
    assert index.find("nothing like it") is None
    assert scans == ["voxling-app-index"]  # one scan, on its own thread
    assert index.age() < 5
    index.refresh().wait(5)
    assert len(scans) == 2


def test_app_index_survives_a_failing_source(monkeypatch):
    def broken():
        raise OSError("no AppsFolder here")

    monkeypatch.setattr(sh, "_start_menu_entries", lambda: [E("Blender", "shortcut", "b.lnk")])
    monkeypatch.setattr(sh, "_apps_folder_entries", broken)
    monkeypatch.setattr(sh, "_Com", type("NoCom", (), {"__enter__": lambda s: s, "__exit__": lambda s, *e: False}))
    assert [e.name for e in AppIndex().entries()] == ["Blender"]


# --------------------------------------------------------------------------- live, read-only


@windows_only
def test_live_elevation_and_folders():
    s = WindowsShell(warm_index=False)
    assert s.is_elevated() in (True, False)
    assert sh.is_elevated() == s.is_elevated()
    downloads = sh.known_folder_path(sh._KNOWN_FOLDERS["downloads"][0])
    assert downloads and os.path.isdir(downloads)
    assert sh.known_folder_path("{00000000-0000-0000-0000-000000000000}") is None


@windows_only
def test_live_own_process_facts():
    s = WindowsShell(warm_index=False)
    app, elevated = s._process_facts(sh._api(), os.getpid())
    assert app == os.path.splitext(os.path.basename(sys.executable))[0].lower()
    assert elevated is False  # never "more privileged than ourselves"
    assert s._process_facts(sh._api(), 0) == ("", True)  # no owner: never drive it (fail closed)
    level = sh._token_integrity(sh._api(), sh._api().kernel32.GetCurrentProcess())
    assert level is not None and level >= 0x1000


@windows_only
def test_live_well_known_apps_resolve_on_this_pc():
    s = WindowsShell(warm_index=False)
    kind, path, name = s.resolve("notepad")
    assert kind == "exe" and os.path.lexists(path) and name == "Notepad"
    assert s.resolve("file explorer")[1].lower().endswith("explorer.exe")
    assert s.resolve("command prompt")[1].lower().endswith("cmd.exe")
    assert s.resolve("task manager")[2] == "Task Manager"
    assert s.resolve("settings") == ("uri", "ms-settings:", "Settings")


@windows_only
def test_live_app_index_builds():
    index = AppIndex()
    assert index.warm().wait(60), "the app index did not finish"
    entries = index.entries()
    assert entries, "no Start Menu shortcuts or Store apps were found"
    assert all(e.kind in ("shortcut", "aumid") and e.name and e.value for e in entries)
    assert any(e.kind == "shortcut" for e in entries)
    assert any(e.kind == "aumid" for e in entries), "shell:AppsFolder could not be listed"
    assert 0 < index.build_seconds < 60
    for e in entries:
        if e.kind == "shortcut":
            assert os.path.isabs(e.value)


@windows_only
def test_live_foreground_is_a_real_window_and_never_ours():
    s = WindowsShell(warm_index=False)
    info = s.foreground()
    if info is None:
        pytest.skip("no foreground window right now (locked or secure desktop)")
    assert isinstance(info, WindowInfo)
    assert info.hwnd and info.pid and info.own is False
    assert info.pid != os.getpid()
    assert info.app == info.app.lower() and not info.app.endswith(".exe")
    assert info.rect[2] > 0 and info.rect[3] > 0
    again = s.window_info(info.hwnd)
    assert again is not None and again.hwnd == info.hwnd and again.pid == info.pid
    assert s.window_info(0) is None


@windows_only
@pytest.mark.desktop
def test_live_own_windows_are_skipped(monkeypatch):
    from voxling.win import dpi
    from voxling.win.capture import ScreenCapture
    from tests.test_win_capture import ColourWindow

    dpi.ensure_dpi_aware()
    primary = ScreenCapture().displays()[0]
    s = WindowsShell(warm_index=False)
    with ColourWindow(primary.x + 90, primary.y + 220, 100, 100, rgb=(0, 200, 255)) as win:
        mine = s.window_info(win.hwnd)
        assert mine is not None and mine.own is True and mine.pid == os.getpid()
        assert mine.rect == (primary.x + 90, primary.y + 220, 100, 100)  # physical pixels, mixed DPI or not
        s.register_own_window(win.hwnd)

        # The point is inside our window: window_at looks through it.
        under = s.window_at(primary.x + 140, primary.y + 270)
        assert under is None or (under.hwnd != win.hwnd and under.own is False)

        # Pretend our window has the focus: foreground() answers with the next real window.
        L = sh._api()
        monkeypatch.setattr(L.user32, "GetForegroundWindow", lambda: win.hwnd)
        fg = s.foreground()
        assert fg is None or (fg.hwnd != win.hwnd and fg.own is False and fg.pid != os.getpid())
        monkeypatch.undo()

        # Capture exclusion works for our own windows...
        assert s.exclude_from_capture(win.hwnd) is True
        assert win.affinity() in (sh.WDA_EXCLUDEFROMCAPTURE, sh.WDA_MONITOR)
    # ...and is refused for other processes' windows (Windows does not allow it).
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    u.FindWindowW.restype = wintypes.HWND
    tray = u.FindWindowW("Shell_TrayWnd", None)
    if tray:
        assert sh.exclude_from_capture(tray) is False


@windows_only
def test_live_window_at_pointer():
    from voxling.win.capture import ScreenCapture

    s = WindowsShell(warm_index=False)
    x, y = ScreenCapture().cursor_pos()
    info = s.window_at(x, y)
    if info is None:
        pytest.skip("nothing under the pointer")
    assert info.own is False and info.hwnd
    rx, ry, rw, rh = info.rect
    assert rw > 0 and rh > 0
