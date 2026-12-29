from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from voxling.mac.actions import MacAction, MacActionError, match_action, perform_action


@pytest.mark.parametrize(("text", "action"), [
    ("open Calculator", MacAction.CALCULATOR),
    ("open Safari", MacAction.SAFARI),
    ("open Apple Mail", MacAction.MAIL),
    ("open Calendar", MacAction.CALENDAR),
    ("open Reminders", MacAction.REMINDERS),
    ("open Microsoft Outlook", MacAction.OUTLOOK),
    ("افتح التقويم", MacAction.CALENDAR),
    ("open Pages", MacAction.PAGES),
    ("open Numbers", MacAction.NUMBERS),
    ("open Keynote", MacAction.KEYNOTE),
    ("open Microsoft Word", MacAction.WORD),
    ("open Excel", MacAction.EXCEL),
    ("open the Microsoft PowerPoint!", MacAction.POWERPOINT),
    ("افتح إكسل", MacAction.EXCEL),
    ("  OPEN   THE Calculator!  ", MacAction.CALCULATOR),
    ("اِفْتَح الآلة الحاسبة؟", MacAction.CALCULATOR),
    ("إفتح الحاسبة", MacAction.CALCULATOR),
    ("open Notes", MacAction.NOTES),
    ("افتح الملاحظات", MacAction.NOTES),
    ("open Finder", MacAction.FINDER),
    ("افتح فايندر", MacAction.FINDER),
    ("open the Downloads folder", MacAction.DOWNLOADS),
    ("افتح مجلد التنزيلات", MacAction.DOWNLOADS),
    ("open Documents", MacAction.DOCUMENTS),
    ("افتح المستندات", MacAction.DOCUMENTS),
])
def test_match_action_without_appkit(monkeypatch, text, action):
    monkeypatch.setitem(sys.modules, "AppKit", None)

    assert match_action(text) is action
    assert action.title == f"Open {action.value}"
    assert not action.uses_automation


@pytest.mark.parametrize(("text", "action"), [
    ("new Pages document", MacAction.NEW_PAGES_DOCUMENT),
    ("create a Numbers spreadsheet", MacAction.NEW_NUMBERS_SPREADSHEET),
    ("new presentation in Keynote", MacAction.NEW_KEYNOTE_PRESENTATION),
    ("  CREATE  a new Microsoft Word document! ", MacAction.NEW_WORD_DOCUMENT),
    ("new Excel workbook", MacAction.NEW_EXCEL_WORKBOOK),
    ("new PowerPoint presentation", MacAction.NEW_POWERPOINT_PRESENTATION),
    ("new note", MacAction.NEW_NOTE),
    ("أنشِئ مستند وورد جديد", MacAction.NEW_WORD_DOCUMENT),
    ("أنشئ ملاحظة محلية", MacAction.NEW_NOTE),
])
def test_matches_complete_creation_commands_offline(monkeypatch, text, action):
    monkeypatch.setitem(sys.modules, "AppKit", None)

    assert match_action(text) is action
    assert action.uses_automation
    assert action.title == f"Create {action.value}"


@pytest.mark.parametrize("text", [
    "",
    "what is Calculator?",
    "open Terminal",
    "open /Applications/Calculator.app",
    "open com.apple.calculator",
    "open https://example.test",
    "open ~/Downloads/anything",
    "open Calculator and open Notes",
    "open Calculator; open Notes",
    "open /Applications/Microsoft Word.app",
    "open com.microsoft.Word",
    "new Word document; open Notes",
    "new Word document with a report",
    "create an Excel workbook at ~/Downloads",
    "new note named Draft",
    "new note\nnew note",
    "save Word document",
    "send new note",
    "delete a note",
    "open Calculator\nopen Notes",
    "افتح التنزيلات ثم افتح الملاحظات",
])
def test_rejects_unlisted_or_combined_commands(text):
    assert match_action(text) is None


class FakeWorkspace:
    def __init__(self):
        self.opened_apps = []
        self.opened_folders = []
        self.app_urls = {}
        self.bundle_requests = []
        self.succeeds = True

    def URLForApplicationWithBundleIdentifier_(self, bundle_id):
        self.bundle_requests.append(bundle_id)
        return self.app_urls.get(bundle_id)

    def openURL_(self, url):
        self.opened_apps.append(url)
        return self.succeeds

    def selectFile_inFileViewerRootedAtPath_(self, file, folder):
        self.opened_folders.append((file, folder))
        return self.succeeds


@pytest.fixture
def native(monkeypatch):
    workspace = FakeWorkspace()
    app_ids = {
        "/System/Applications/Calculator.app": "com.apple.calculator",
        "/System/Applications/Notes.app": "com.apple.Notes",
        "/System/Library/CoreServices/Finder.app": "com.apple.finder",
        "/System/Applications/Mail.app": "com.apple.mail",
        "/System/Applications/Calendar.app": "com.apple.iCal",
        "/System/Applications/Reminders.app": "com.apple.reminders",
    }
    directories = {
        9: "/Users/test/Documents",
        15: "/Users/test/Downloads",
    }
    directory_requests = []

    def bundle_for_path(path):
        if path not in app_ids:
            return None
        return SimpleNamespace(bundleIdentifier=lambda: app_ids[path], bundleURL=lambda: path)

    def directory_urls(directory, domain):
        directory_requests.append((directory, domain))
        if directory not in directories:
            return []
        return [SimpleNamespace(path=lambda: directories[directory])]

    appkit = SimpleNamespace(NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: workspace))
    foundation = SimpleNamespace(
        NSBundle=SimpleNamespace(bundleWithPath_=bundle_for_path),
        NSFileManager=SimpleNamespace(
            defaultManager=lambda: SimpleNamespace(URLsForDirectory_inDomains_=directory_urls),
        ),
        NSDocumentDirectory=9,
        NSDownloadsDirectory=15,
        NSUserDomainMask=1,
    )
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    return workspace, app_ids, directories, directory_requests


@pytest.mark.parametrize(("action", "path"), [
    (MacAction.CALCULATOR, "/System/Applications/Calculator.app"),
    (MacAction.NOTES, "/System/Applications/Notes.app"),
    (MacAction.FINDER, "/System/Library/CoreServices/Finder.app"),
    (MacAction.MAIL, "/System/Applications/Mail.app"),
    (MacAction.CALENDAR, "/System/Applications/Calendar.app"),
    (MacAction.REMINDERS, "/System/Applications/Reminders.app"),
])
def test_opens_only_system_app(native, action, path):
    workspace, _, _, _ = native

    assert perform_action(action) == f"macOS accepted the request to open {action.value}."
    assert workspace.opened_apps == [path]
    assert workspace.opened_folders == []


@pytest.mark.parametrize(("action", "directory"), [
    (MacAction.DOWNLOADS, 15),
    (MacAction.DOCUMENTS, 9),
])
def test_opens_standard_user_directory_in_finder(native, action, directory):
    workspace, _, directories, directory_requests = native

    assert perform_action(action) == f"macOS accepted the request to open {action.value}."
    assert directory_requests == [(directory, 1)]
    assert workspace.opened_apps == []
    assert workspace.opened_folders == [(None, directories[directory])]


@pytest.mark.parametrize("bundle_id", [None, "test.example.Calculator"])
def test_rejects_missing_or_unexpected_apple_bundle(native, bundle_id):
    workspace, app_ids, _, _ = native
    path = "/System/Applications/Calculator.app"
    del app_ids[path]
    if bundle_id is not None:
        app_ids[path] = bundle_id

    with pytest.raises(MacActionError, match=r"^Calculator is unavailable on this Mac\.$"):
        perform_action(MacAction.CALCULATOR)
    assert workspace.opened_apps == []


def test_missing_directory_does_not_open_finder(native):
    workspace, _, directories, _ = native
    directories.clear()

    with pytest.raises(MacActionError, match=r"^Could not open Downloads\.$"):
        perform_action(MacAction.DOWNLOADS)
    assert workspace.opened_folders == []


def test_workspace_failure_returns_a_readable_error(native):
    workspace, _, _, _ = native
    workspace.succeeds = False

    with pytest.raises(MacActionError, match=r"^Could not open Notes\.$"):
        perform_action(MacAction.NOTES)


def test_rejects_non_action_before_opening_anything(native):
    workspace, _, _, _ = native

    with pytest.raises(MacActionError, match="unavailable"):
        perform_action("/System/Applications/Calculator.app")
    assert workspace.opened_apps == []
    assert workspace.opened_folders == []


def test_appkit_import_failure_returns_a_readable_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "AppKit", None)

    with pytest.raises(MacActionError, match="Install PyObjC AppKit"):
        perform_action(MacAction.CALCULATOR)


@pytest.mark.parametrize(("action", "bundle"), [
    (MacAction.SAFARI, "com.apple.Safari"),
    (MacAction.OUTLOOK, "com.microsoft.Outlook"),
    (MacAction.PAGES, "com.apple.iWork.Pages"),
    (MacAction.NUMBERS, "com.apple.iWork.Numbers"),
    (MacAction.KEYNOTE, "com.apple.iWork.Keynote"),
    (MacAction.WORD, "com.microsoft.Word"),
    (MacAction.EXCEL, "com.microsoft.Excel"),
    (MacAction.POWERPOINT, "com.microsoft.Powerpoint"),
])
def test_opens_registered_productivity_app(native, action, bundle):
    workspace, _, _, _ = native
    url = f"/Applications/{action.value}.app"
    workspace.app_urls = {bundle: url}

    assert perform_action(action) == f"macOS accepted the request to open {action.value}."
    assert workspace.bundle_requests == [bundle]
    assert workspace.opened_apps == [url]


def test_missing_app_does_not_start_automation(monkeypatch, native):
    from voxling.mac import actions

    monkeypatch.setattr(actions, "create_in_app", lambda *_: pytest.fail("App is unavailable"))

    with pytest.raises(MacActionError, match=r"Microsoft Word is unavailable"):
        perform_action(MacAction.NEW_WORD_DOCUMENT)
    with pytest.raises(MacActionError, match=r"Microsoft Word is unavailable"):
        perform_action(MacAction.WORD)


def test_creates_in_the_approved_app(monkeypatch, native):
    from voxling.mac import actions

    workspace, _, _, _ = native
    bundle = "com.microsoft.Excel"
    workspace.app_urls = {bundle: "/Applications/Microsoft Excel.app"}
    calls = []
    monkeypatch.setattr(actions, "create_in_app", lambda *args: calls.append(args))

    assert perform_action(MacAction.NEW_EXCEL_WORKBOOK) == "Created an Excel workbook."
    assert calls == [(bundle, "Microsoft Excel")]
    assert workspace.bundle_requests == [bundle]


def test_formats_native_automation_failures(monkeypatch, native):
    from voxling.mac import productivity

    def denied(*args, **kwargs):
        return SimpleNamespace(returncode=1, stderr="untrusted details (-1743)")

    monkeypatch.setattr(productivity.subprocess, "run", denied)

    with pytest.raises(MacActionError, match=r"Allow Automation for Notes in System Settings"):
        perform_action(MacAction.NEW_NOTE)
