"""Shared test set-up."""
import functools
import os
import sys

import pytest

from tests.windows_only import windows_only


# --------------------------------------------------------------------------- what this PC has
# Tests that need a real part of the PC carry a marker (registered in pyproject.toml). Where the
# part is missing, as on a GitHub runner, they skip with the reason; where it is there they run.


@functools.cache
def _no_desktop() -> str | None:
    """Why real windows, screen capture and UI Automation cannot work here; None when they can."""
    if sys.platform != "win32":
        return "needs a Windows desktop"
    if os.environ.get("VOXLING_TESTS_NO_DESKTOP"):
        return "VOXLING_TESTS_NO_DESKTOP is set: no tests of real windows, the screen or UI Automation"
    import ctypes
    from ctypes import wintypes

    class UserObjectFlags(ctypes.Structure):
        _fields_ = [("fInherit", wintypes.BOOL), ("fReserved", wintypes.BOOL), ("dwFlags", wintypes.DWORD)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetProcessWindowStation.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                 wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    flags, needed = UserObjectFlags(), wintypes.DWORD()
    station = user32.GetProcessWindowStation()
    uoi_flags, wsf_visible = 1, 0x0001
    if not (station and user32.GetUserObjectInformationW(station, uoi_flags, ctypes.byref(flags),
                                                          ctypes.sizeof(flags), ctypes.byref(needed))
            and flags.dwFlags & wsf_visible):
        return "no interactive desktop: this process runs without one (as a service does)"
    if user32.GetSystemMetrics(0) <= 0 or user32.GetSystemMetrics(1) <= 0:  # SM_CXSCREEN, SM_CYSCREEN
        return "no interactive desktop: Windows reports no screen"
    return None


@functools.cache
def _no_audio_output() -> str | None:
    """Why there is no sound output device to read the volume of; None when there is one."""
    if sys.platform != "win32":
        return "needs Windows audio"
    import ctypes

    if ctypes.WinDLL("winmm").waveOutGetNumDevs() == 0:
        return "no sound output device on this PC (a GitHub runner has none)"
    return None


_NEEDS = {"desktop": _no_desktop, "audio_output": _no_audio_output}


def pytest_collection_modifyitems(config, items):
    for item in items:
        if sys.platform != "win32" and (reason := windows_only(item.path.name, item.originalname)):
            item.add_marker(pytest.mark.skip(reason=f"Windows only: {reason}"))
        for name, missing in _NEEDS.items():
            if item.get_closest_marker(name) is not None and (reason := missing()):
                item.add_marker(pytest.mark.skip(reason=f"{name}: {reason}"))


@pytest.fixture(autouse=True)
def _never_the_users_own_voxling_folder(tmp_path_factory, monkeypatch):
    """Settings, connections.json, history and memory live in a throwaway folder for every test, so no
    test reads or writes the user's real %APPDATA%\\Voxling or %LOCALAPPDATA%\\Voxling. A test that needs a
    folder of its own still sets VOXLING_HOME itself, on top of this one."""
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path_factory.mktemp("voxling-home")))
    monkeypatch.delenv("VAYKE_HOME", raising=False)  # the old name, still read: never one from the shell
    yield


@pytest.fixture(autouse=True)
def _never_the_real_environment(monkeypatch):
    """After an install Voxling adds the new PATH to its own process and tells every window the environment changed
    (core.installs.path_after_install): no test changes this process's PATH for later tests or broadcasts to the
    user's windows. Tests of those steps fake the registry read and the broadcast on top of this."""
    from voxling.core import installs

    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))  # restored after the test, whatever it added
    monkeypatch.setattr(installs, "_send_setting_change", lambda: False)
    yield


@pytest.fixture(autouse=True)
def _never_this_macs_own_apps(request, tmp_path_factory, monkeypatch):
    """The Mac tests run on real Macs too, where a name finds a real app and opens it. They see no installed app unless
    they make some (tests/test_mac_apps.py, ``folder``), and what they would open is refused and fails the test.
    tests/test_mac_real_screen.py opens its own browsers on purpose."""
    if not request.node.path.name.startswith("test_mac_") or request.node.path.name == "test_mac_real_screen.py":
        yield
        return
    from tests import mac_guard

    tried: list[str] = []
    mac_guard.shut(monkeypatch, tmp_path_factory.mktemp("no-apps"), tried)
    yield
    assert not tried, f"this test opened something for real: {tried}"


@pytest.fixture(autouse=True)
def _screen_capture_through_gdi():
    """Tests capture through GDI (mss), which most of them replace with a made-up screen; the GPU paths
    (win.gpu_capture) read the real compositor and are tested on windows the tests make, by tests that
    pick a backend themselves (capture.set_capture_backend)."""
    from voxling.win import capture

    capture.set_capture_backend("gdi")
    yield
    capture.set_capture_backend("gdi")


@pytest.fixture(autouse=True)
def _fresh_session_approvals():
    """A mouse approval "for the session" lives as long as the process; each test starts without one."""
    from voxling.brain.executor import forget_session_approvals

    forget_session_approvals()
    yield
    forget_session_approvals()


@pytest.fixture(autouse=True)
def _private_mode_off():
    """Private mode is one switch for the whole process (core.private): each test starts with it off."""
    from voxling.core import private

    private.reset_for_tests()
    yield
    private.reset_for_tests()


@pytest.fixture(autouse=True)
def _never_drive_the_real_paint(monkeypatch):
    """draw.picture draws live in a Paint window that is open: no test may drive the user's real Paint.
    Tests of the live route set their own fake on top of this one."""
    from voxling.skills import draw

    def no_live_paint(args, picture, stop):
        raise RuntimeError("tests never draw in a real Paint")

    monkeypatch.setattr(draw, "_live_route", no_live_paint)
    monkeypatch.setattr(draw, "_launch_paint", lambda path: False)
    yield


@pytest.fixture(autouse=True)
def _never_ask_the_real_explorer(monkeypatch):
    """files.open looks for the File Explorer window of the folder it opened: tests see none, and wait for none,
    unless they set their own."""
    from voxling.skills import files

    monkeypatch.setattr(files, "FOLDERS_SHOWN", lambda timeout_s: [])
    monkeypatch.setattr(files, "FOLDER_SHOWN_S", 0.0)
    yield


@pytest.fixture(autouse=True)
def _private_spending_ledger(tmp_path_factory):
    """Paid calls made in tests are booked in a throwaway ledger, never in the user's data folder."""
    from voxling.core import spending

    old = spending.use_ledger(spending.Ledger(tmp_path_factory.mktemp("spending")))
    yield
    spending.use_ledger(old)


@pytest.fixture(autouse=True)
def _never_the_real_undo(monkeypatch, tmp_path):
    """Undo (voxling.skills.undo) never reaches the real Recycle Bin or desktop, Office snapshots go to the
    test's own folder, and each test starts with no job to undo."""
    from voxling.brain.undo import JOURNAL
    from voxling.skills import undo

    def no_real_bin(paths, since, until=None):
        raise RuntimeError("tests never restore from the real Recycle Bin")

    def no_real_desktop(positions, sort):
        raise RuntimeError("tests never move the real desktop icons")

    monkeypatch.setattr(undo, "RESTORER", no_real_bin)
    monkeypatch.setattr(undo, "DESKTOP_RESTORER", no_real_desktop)
    folder = tmp_path / "_undo_snapshots"

    def test_undo_dir():
        folder.mkdir(exist_ok=True)
        return folder

    monkeypatch.setattr(undo, "undo_dir", test_undo_dir)
    JOURNAL.clear()
    yield
    JOURNAL.clear()


@pytest.fixture(autouse=True)
def _never_touch_the_real_browsers(monkeypatch):
    """No test reads the real browser list, starts a browser, saves the real settings file, reads the real
    YouTube tabs or moves real media. Tests of browser choice and web mail set their own stand-ins on top."""
    from voxling.skills import browsers, calendar_change, events, google_calendar, video, web, webmail, teams_guests

    monkeypatch.setattr(browsers, "INSTALLED", lambda: [])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: "")
    monkeypatch.setattr(browsers, "MAIL_HANDLER", lambda: "Outlook.URL.mailto.15")
    monkeypatch.setattr(browsers, "WINDOWS", lambda: [])
    monkeypatch.setattr(browsers, "LAUNCH", lambda b, url: pytest.fail("a test started a real browser"))
    monkeypatch.setattr(browsers, "SAVE", lambda settings: None)
    monkeypatch.setattr(video, "SEEK", lambda app, title, seconds: None)
    monkeypatch.setattr(video, "SELECT_TAB", lambda hwnd: ("none", ""))
    monkeypatch.setattr(video, "ACTIVATE", lambda hwnd: pytest.fail("a test brought a real window to the front"))
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("a test drove a real browser window"))
    monkeypatch.setattr(web, "TABS", lambda key: None)  # the tab strips cannot be read
    monkeypatch.setattr(web, "LAUNCH_TABS", lambda b, links: pytest.fail("a test started a real browser"))
    # The way without a known browser (none is installed here) goes past ``browsers.LAUNCH``: Windows opens the address.
    monkeypatch.setattr(web, "OPENER", lambda url: pytest.fail("a test opened a page in the real browser"))
    monkeypatch.setattr(google_calendar, "HANDS", lambda: pytest.fail("a test read a real Google Calendar window"))
    monkeypatch.setattr(calendar_change, "HANDS", lambda: pytest.fail("a test read a real calendar window"))
    monkeypatch.setattr(teams_guests, "HANDS", lambda: pytest.fail("a test read a real Teams window"))
    monkeypatch.setattr(events, "OPEN_IN_TEAMS", lambda uri, progid: pytest.fail("a test opened a form in the real Teams"))
    monkeypatch.setattr(web, "SLEEP", lambda s: None)
    from voxling.skills import web_read, web_results

    # A search's results are never read from a real browser, and Wikipedia is never asked.
    monkeypatch.setattr(web_results, "READ", lambda url, site, domain, app: web_results.Found(why="not read in tests"))
    monkeypatch.setattr(web_results, "ARTICLE", lambda query, lang: web_results.Article(why="not asked in tests"))
    monkeypatch.setattr(web_results, "SLEEP", lambda s: None)
    # YouTube's pages and a site's search description are never fetched for real, and nothing waits for a real tab.
    from voxling.skills import web_go, youtube

    def no_fetch(url):
        raise web_read.FetchFailed(web_read.UNREACHABLE)

    monkeypatch.setattr(youtube, "FETCH", no_fetch)
    monkeypatch.setattr(web_go, "FETCH", no_fetch)
    monkeypatch.setattr(web_go, "SLEEP", lambda s: None)
    monkeypatch.setattr(video, "BACKOFF_S", 0.0)
    web_read._RECENT.clear()
    browsers.forget_session_choice()
    webmail.forget_presses()
    webmail.forget_drafts()
    webmail.forget_open_before()
    # A stand-in mail page is the page the browser opens for a new email: it is not there while the skill looks at
    # the emails that are open before it starts the browser (only one marked ``open_before`` is).
    looked = webmail.open_before

    def before_the_launch(ui, service, app=""):
        from tests.test_browser_tasks import NOT_YET

        NOT_YET[0] = True
        try:
            return looked(ui, service, app)
        finally:
            NOT_YET[0] = False

    monkeypatch.setattr(webmail, "open_before", before_the_launch)
    yield
    browsers.forget_session_choice()
    webmail.forget_presses()
    webmail.forget_drafts()
    webmail.forget_open_before()


@pytest.fixture(autouse=True)
def _never_the_users_open_office_documents(monkeypatch):
    """Before attaching, Voxling looks for the file among the documents open in Office (``office.ready_to_attach``).
    In tests it looks only in a test's own COM layer (a fake, or a private hidden instance), never the user's."""
    from voxling.skills import office

    def layer():
        com = office.com_layer()
        return None if isinstance(com, office.RealCom) and not com.private else com

    monkeypatch.setattr(office, "ATTACH_COM", layer)


@pytest.fixture(autouse=True)
def _never_the_real_search_index(monkeypatch):
    """files.find asks Windows Search first; in tests the index is down (None), so searches walk the
    test's own folders as before. Tests of the index stage set their own fake on top."""
    from voxling.skills import files

    monkeypatch.setattr(files, "SEARCH_INDEX", lambda *a, **kw: None, raising=False)


@pytest.fixture(autouse=True)
def _never_read_the_real_windows_for_secrets(monkeypatch):
    """The screenshot skill's own mask (``secret_mask.for_this_pc``) would read the real window in front
    with UI Automation: in tests it sees no window, so it reads nothing. Tests of masking set their own."""
    from voxling.win import secret_mask

    class _NoFront:
        def foreground(self):
            return None

    monkeypatch.setattr(secret_mask, "for_this_pc", lambda: secret_mask.SecretMask(_NoFront(), None))


@pytest.fixture(autouse=True)
def _glass_sees_an_unlocked_session(monkeypatch):
    """The glass stops capturing while the session is locked (glass_hub.screen_locked). Tests run
    whether or not someone locked this PC meanwhile; the lock tests set their own answer on top."""
    from voxling.ui import glass_hub

    monkeypatch.setattr(glass_hub, "screen_locked", lambda: False)
    shared = glass_hub.shared()
    shared._locked, shared._lock_read = False, -1e9
    yield
    shared._locked, shared._lock_read = False, -1e9


@pytest.fixture(autouse=True)
def _no_own_clipboard_copy_left_over():
    """Voxling's own clipboard copy (``clipboard.note_own_copy``) is noted per process: a test's fake
    clipboard.set must not make a later test's clipboard.read skip its question."""
    from voxling.skills import clipboard

    clipboard._own.update(seq=None, when=0.0, job=None)
    yield
    clipboard._own.update(seq=None, when=0.0, job=None)


# --------------------------------------------------------------------------- the user's windows


@pytest.fixture(autouse=True)
def no_window_is_followed(monkeypatch):
    """``WindowsShell`` watches for the window of what it starts and maximises it: never in a test, where the
    windows are the user's (a test of the watching itself has made-up ones, or a desktop of its own)."""
    from voxling.skills import new_window

    monkeypatch.setattr(new_window, "ENABLED", False)
