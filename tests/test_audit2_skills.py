"""Regression tests for the second audit's findings in the background skills: quiet-mode
command bypasses (C3, H16), path checks at the one choke point (C4), confirmation kinds that
"Ask before risky actions" may never skip (C5), code runners behind app names (H17), private
files inside zipped or copied folders (H18), local web addresses (H21), the known-folder lookup
(H28) and the smaller files/apps/web findings.

Nothing here touches the user's real settings or data folders: paths there are only checked as
text, with APPDATA, LOCALAPPDATA and VOXLING_HOME pointed at temporary folders.
"""
from __future__ import annotations

import asyncio
import ctypes
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core.types import ActionResult
from voxling.skills import apps, base, command as cm, files, web
from voxling.skills.base import REGISTRY, SkillContext, UnsafePath, load_all
from voxling.skills.runner import SKIPPABLE_KINDS, SkillRunner

load_all()
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
PS, CMD = "powershell", "cmd"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
        (tmp_path / name).mkdir()
    return tmp_path


@pytest.fixture
def ctx(home: Path) -> SkillContext:
    return SkillContext(settings=SimpleNamespace(command_policy="quiet"), home=home)


@pytest.fixture(autouse=True)
def fakes(monkeypatch, tmp_path):
    """No test reaches the real Recycle Bin, opener or Explorer."""
    opened: list[Path] = []
    monkeypatch.setattr(files, "RECYCLER", lambda paths: None)
    monkeypatch.setattr(files, "OPENER", lambda p: (opened.append(Path(p)) is None, "Opened"))
    monkeypatch.setattr(files, "REVEALER", lambda p: None)
    monkeypatch.setattr(web, "OPENER", lambda url: (True, "Opened"))
    return opened


def risk(name, args, context):
    return REGISTRY[name].risk(dict(args), context)


def run(name, args, context):
    return asyncio.run(REGISTRY[name].run(dict(args), context))


# =========================================================================== C3: quiet mode


QUIET_BYPASSES = [
    # the audit's verified bypasses
    ("[System.Diagnostics.Process]::'Start'('calc')", PS),
    ("$m='Start'; [System.Diagnostics.Process]::$m('calc')", PS),
    ("$s=[scriptblock]::Create('calc'); $s.Invoke()", PS),
    ("echo 'hi' >$null./pwn.txt", PS),
    ('echo hi >nul"evil.bat"', CMD),
    # the same families, said another way
    ("Get-Date >$null/x.ps1", PS),
    ("Get-Process | ForEach-Object Kill", PS),
    ("Get-ChildItem | % { Remove-Item $_ }", PS),
    ("& 'calc'", PS),
    ("Get-Date; .\\run.ps1", PS),
    ("Write-Output @{a=1}", PS),
    ("dir 1>nul\"x.cmd\"", CMD),
]


@pytest.mark.parametrize("command, shell", QUIET_BYPASSES)
def test_quiet_mode_never_runs_code_or_writes_files(command, shell):
    verdict = cm.command_risk(command, shell, "quiet")
    assert verdict.level in ("confirm", "deny"), command
    assert not (cm.cmd_read_only(command) if shell == CMD else cm.ps_read_only(command))


H16_NOT_QUIET = [
    ('echo "%OPENAI_API_KEY%"', CMD),  # cmd expands variables inside quotes too
    ("echo %OPENAI_API_KEY%", CMD),
    ("type .env", CMD),  # reading a file
    ("findstr key secrets.txt", CMD),  # findstr given a file reads it
    ("dir \\\\server\\share", CMD),  # a share makes Windows sign in to the server
    ('dir "\\\\server\\share"', CMD),
    ("tasklist /s otherpc", CMD),
    ("Get-Content .env", PS),
    ("gc ~\\.ssh\\id_rsa", PS),
    ("cat notes.txt", PS),
    ("Get-ChildItem env:", PS),
    ("gci Env:\\OPENAI_API_KEY", PS),
    ("Get-Item 'env:OPENAI_API_KEY'", PS),
    ("Get-ChildItem variable:", PS),
    ("Test-NetConnection example.com -Port 445", PS),
    ("Get-ChildItem \\\\server\\share", PS),
    ("Get-ChildItem '\\\\server\\share'", PS),
    ("Get-Help Get-Process -Onl", PS),  # PowerShell reads "-Onl" as -Online
    ("Get-Process -OutF x.txt", PS),
    ("Get-Process -AsJ", PS),
    ("Get-Process -Comp otherpc", PS),
    ("Get-CimInstance Win32_Process -ComputerName otherpc", PS),
    ("Get-ChildItem | Select-String password", PS),  # files piped in are read
    ("Get-BitLockerVolume", PS),
    ("Get-Clipboard", PS),
]


@pytest.mark.parametrize("command, shell", H16_NOT_QUIET)
def test_quiet_mode_does_not_read_secrets_or_reach_other_computers(command, shell):
    assert cm.command_risk(command, shell, "quiet").level != "safe", command


def test_simple_read_only_commands_still_run_quietly():
    for command, shell in (("Get-Date", PS), ("Get-Process | Sort-Object CPU -Descending | Select-Object -First 5", PS),
                           ("Get-Service | Where-Object Status -eq 'Running'", PS), ("Test-Path C:\\Windows", PS),
                           ("ipconfig /all", CMD), ("tasklist | findstr chrome", CMD), ("whoami", CMD),
                           ("dir /s *.txt 2>nul", CMD), ("echo %USERPROFILE%", CMD)):
        assert cm.command_risk(command, shell, "quiet").level == "safe", command


def test_cwd_is_checked(ctx, home, monkeypatch):
    startup = home / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    verdict = risk("command.run", {"command": "Get-Date", "cwd": str(startup)}, ctx)
    assert verdict.level == "deny" and "start on its own" in verdict.reason
    for unsafe in ("\\\\server\\share", "\\\\?\\C:\\Windows", "~\\.ssh"):
        assert risk("command.run", {"command": "Get-Date", "cwd": unsafe}, ctx).level == "deny", unsafe
    # quiet, but in another app's data: it asks, and says where it runs
    other = home / "AppData" / "Local" / "SomeApp"
    other.mkdir(parents=True)
    verdict = risk("command.run", {"command": "Get-Date", "cwd": str(other)}, ctx)
    assert verdict.level == "confirm" and verdict.kind == "command" and str(other) in verdict.reason
    assert risk("command.run", {"command": "Get-Date", "cwd": str(home / "Documents")}, ctx).level == "safe"
    # the run refuses too, in case the risk check was skipped
    res = run("command.run", {"command": "Get-Date", "cwd": str(startup)}, ctx)
    assert not res.ok and "start on its own" in res.error


# =========================================================================== H16: the rest


def test_continued_lines_do_not_hide_a_denied_command():
    for command in ("schtasks `\n /create /tn x /tr calc.exe /sc onlogon",
                    "Get-Date; schtasks `\r\n /create /tn x /tr calc.exe /sc onlogon",
                    "reg `\n add HKLM\\SOFTWARE\\Foo /v Bar /d 1 /f"):
        assert cm.command_risk(command, PS, "ask").level == "deny", command


def test_the_runner_waits_longer_than_the_command_may_take():
    runner = SkillRunner(SimpleNamespace(skills_enabled=True))
    assert runner.time_limit("command.run") > cm.MAX_TIMEOUT_S + 5


def _alive(pid: int) -> bool:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.OpenProcess(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_uint32()
        return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def _child_command(pid_file: Path) -> str:
    # a hidden child that outlives its parent unless the whole tree is ended
    return (f"$p = Start-Process -FilePath ping.exe -ArgumentList '-n','60','127.0.0.1' -PassThru "
            f"-WindowStyle Hidden; Set-Content -LiteralPath '{pid_file}' -Value $p.Id; Wait-Process -Id $p.Id")


def _wait_for(pred, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.1)
    return pred()


@windows_only
def test_cancelling_a_command_ends_its_whole_process_tree(home, monkeypatch):
    shells: list[subprocess.Popen] = []
    real = subprocess.Popen

    def spy(target, **kwargs):
        p = real(target, **kwargs)
        shells.append(p)
        return p

    monkeypatch.setattr(cm.subprocess, "Popen", spy)
    pid_file = home / "child.pid"
    context = SkillContext(settings=SimpleNamespace(command_policy="ask"), home=home)

    async def scenario():
        task = asyncio.create_task(REGISTRY["command.run"].run({"command": _child_command(pid_file),
                                                                "timeout_s": 60}, context))
        await asyncio.to_thread(_wait_for, lambda: pid_file.exists() and pid_file.read_text().strip(), 20)
        task.cancel()  # what Esc twice does
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    child = int(pid_file.read_text().strip())
    assert _wait_for(lambda: not _alive(child) and shells[0].poll() is not None, 10)


@windows_only
def test_a_timed_out_command_ends_its_whole_process_tree(home):
    pid_file = home / "child.pid"
    context = SkillContext(settings=SimpleNamespace(command_policy="ask"), home=home)
    res = run("command.run", {"command": _child_command(pid_file), "timeout_s": 4}, context)
    assert not res.ok and res.data["timed_out"]
    assert _wait_for(lambda: not _alive(int(pid_file.read_text().strip())), 10)


@windows_only
def test_command_prompt_does_not_run_a_look_alike_from_the_working_folder(home):
    (home / "whoami.bat").write_text("@echo VOXLING-HIJACKED\r\n", encoding="ascii")
    context = SkillContext(settings=SimpleNamespace(command_policy="ask"), home=home)
    res = run("command.run", {"command": "whoami", "shell": "cmd", "cwd": str(home)}, context)
    assert res.ok and "VOXLING-HIJACKED" not in res.data["stdout"] and res.data["stdout"].strip()


# =========================================================================== C4: one path choke point


BAD_PATHS = [
    "\\\\?\\C:\\Windows\\System32\\test.txt",
    "\\\\.\\PhysicalDrive0",
    "\\??\\C:\\Windows\\win.ini",
    "//?/C:/Windows/win.ini",
    "\\\\server\\share\\sub\\file.txt",
    "//server/share/file.txt",
    "\\\\127.0.0.1\\c$\\x.txt",
    "Desktop\\.env::$DATA",
    "Desktop\\a.bat:hidden",
    "C:\\Users\\x\\notes.txt:Zone.Identifier",
    "CON",
    "Documents\\nul.txt",
    "C:\\Temp\\COM1",
    "Downloads\\lpt1.log",
    "Documents\\aux .txt",
    "Documents\\conin$",
]


@pytest.mark.parametrize("raw", BAD_PATHS)
def test_resolve_path_refuses_device_share_stream_and_reserved_paths(ctx, raw, monkeypatch):
    # refused as text, before anything touches the disk (a share would sign in to the server)
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: pytest.fail("resolve() was reached"))
    with pytest.raises(UnsafePath):
        ctx.resolve_path(raw)


def test_normal_paths_keep_working(ctx, home):
    assert ctx.resolve_path("Desktop\\a.txt") == (home / "Desktop" / "a.txt").resolve()
    assert ctx.resolve_path("Documents") == (home / "Documents").resolve()
    assert ctx.resolve_path("Downloads/report.pdf") == (home / "Downloads" / "report.pdf").resolve()
    assert ctx.resolve_path("Pictures\\Trip 2025\\IMG_01.jpg") == (home / "Pictures" / "Trip 2025" / "IMG_01.jpg").resolve()
    assert ctx.resolve_path("~\\OneDrive\\Documents\\cv.docx") == (home / "OneDrive" / "Documents" / "cv.docx").resolve()
    assert ctx.resolve_path("notes.txt") == (home / "Documents" / "notes.txt").resolve()
    assert ctx.resolve_path("Documents\\console.log").name == "console.log"  # only the exact device names
    assert ctx.resolve_path("Documents\\com10.txt").name == "com10.txt"
    assert str(ctx.resolve_path("D:")).rstrip("\\") == "D:"  # the drive's root, not D:'s last folder
    assert ctx.resolve_path("D:notes").as_posix().lower() == "d:/notes"


def test_onedrive_known_folders_keep_working(tmp_path):
    onedrive = tmp_path / "OneDrive"  # the profile's OneDrive folder, as its folder backup sets it up
    for name in ("Desktop", "Documents"):
        (onedrive / name).mkdir(parents=True)

    class Redirected(SkillContext):
        def known_folder(self, name):
            return onedrive / name if name in ("Desktop", "Documents") else super().known_folder(name)

    context = Redirected(settings=None, home=tmp_path)
    (onedrive / "Desktop" / "a.txt").write_text("x")
    assert context.resolve_path("Desktop\\a.txt") == (onedrive / "Desktop" / "a.txt").resolve()
    assert risk("files.read", {"path": "Desktop\\a.txt"}, context).level == "safe"
    # the redirected folder itself is still one Voxling never moves or deletes
    verdict = risk("files.delete", {"paths": [str(onedrive / "Desktop")]}, context)
    assert verdict.level == "deny"


def test_voxlings_own_settings_and_data_are_never_touched(ctx, tmp_path, monkeypatch):
    monkeypatch.delenv("VOXLING_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    for raw in (tmp_path / "Roaming" / "Voxling" / "settings.json", tmp_path / "Local" / "Voxling" / "runs" / "a.jsonl",
                tmp_path / "Local" / "Voxling" / "voxling-memory.json", tmp_path / "Local" / "Voxling" / "voxling.log"):
        with pytest.raises(UnsafePath):
            ctx.resolve_path(str(raw))
        for name, args in (("files.read", {"path": str(raw)}),
                           ("files.write", {"path": str(raw), "text": "{}", "overwrite": True}),
                           ("files.copy", {"paths": [str(raw)], "to_folder": "Desktop"})):
            assert risk(name, args, ctx).level == "deny", (name, raw)
    # reached through "..", it is refused just the same
    sneaky = str(tmp_path / "Roaming" / "Other" / ".." / "Voxling" / "settings.json")
    assert risk("files.read", {"path": sneaky}, ctx).level == "deny"


def test_with_voxling_home_only_its_settings_and_data_are_guarded(ctx, tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    for raw in (tmp_path / "settings.json", tmp_path / "settings.json.tmp", tmp_path / "ui_state.json",
                tmp_path / "data" / "runs" / "x.jsonl"):
        with pytest.raises(UnsafePath):
            ctx.resolve_path(str(raw))
    assert ctx.resolve_path(str(tmp_path / "Project" / "a.txt")) == (tmp_path / "Project" / "a.txt").resolve()


def test_every_path_skill_refuses_unsafe_paths(ctx, home):
    share = "\\\\server\\share\\x.txt"
    stream = "Desktop\\.env::$DATA"
    for name, args in (("files.read", {"path": stream}), ("files.read", {"path": share}),
                       ("files.write", {"path": "Desktop\\a.bat::$DATA", "text": "x"}),
                       ("files.write", {"path": share, "text": "x"}),
                       ("files.copy", {"paths": ["Documents\\a.txt"], "to_folder": "\\\\server\\share"}),
                       ("files.zip", {"paths": ["Documents"], "to": "\\\\server\\share\\a.zip"}),
                       ("files.list", {"path": "\\\\?\\C:\\Windows"}),
                       ("files.open", {"path": "\\\\server\\share\\setup.exe"}),
                       ("clipboard.screenshot", {"path": "\\\\server\\share\\shot.png"}),
                       ("apps.open_file_with", {"app": "notepad", "path": share}),
                       ("command.run", {"command": "Get-Date", "cwd": "\\\\server\\share"})):
        verdict = risk(name, args, ctx)
        assert verdict.level == "deny", (name, args, verdict)
    res = run("files.read", {"path": "Documents\\CON"}, ctx)  # used to hang reading the console
    assert not res.ok and "device" in res.error


def test_a_redirected_known_folder_on_a_share_is_allowed(monkeypatch):
    share = Path("\\\\fileserver\\users\\me\\Documents")
    monkeypatch.setattr(base, "_windows_known_folder", lambda name: share if name == "Documents" else None)
    base.check_path("\\\\fileserver\\users\\me\\Documents\\report.docx", allow_share=True)
    with pytest.raises(UnsafePath):
        base.check_path("\\\\fileserver\\users\\someone-else\\x.docx", allow_share=True)
    with pytest.raises(UnsafePath):
        base.check_path("\\\\fileserver\\users\\me\\Documents\\report.docx")  # tests' stand-in home: never


# =========================================================================== C5: kinds that always ask


def test_runnable_files_shells_power_and_protected_areas_are_never_skippable(ctx, home):
    other_users = str(files._users_root() / "SomeoneElse" / "Documents")
    checks = [
        ("files.write", {"path": "Desktop\\run.bat", "text": "calc"}),
        ("files.append", {"path": "Desktop\\run.ps1", "text": "calc"}),
        ("files.rename", {"path": "Documents\\a.txt", "new_name": "a.vbs"}),
        ("files.open", {"path": "Downloads\\setup.exe"}),
        ("files.list", {"path": "C:\\Windows"}),
        ("files.find", {"folder": "~\\AppData\\Roaming", "name": "*.txt"}),
        ("files.read", {"path": "~\\AppData\\Roaming\\SomeApp\\config.txt"}),
        ("files.copy", {"paths": [other_users + "\\a.txt"], "to_folder": "Documents"}),
        ("files.zip", {"paths": [other_users], "to": "Documents\\copy.zip"}),
        ("apps.open", {"name": "cmd"}),
        ("apps.open", {"name": "python"}),
        ("apps.open", {"name": "C:\\Users\\x\\Downloads\\setup.exe"}),
        ("apps.open_file_with", {"app": "python", "path": "Documents\\a.py"}),
        ("apps.open_file_with", {"app": "notepad", "path": "Downloads\\x.BAT."}),
        ("apps.force_quit", {"target": "chrome"}),
        ("system.shutdown", {}),
        ("system.restart", {}),
        ("system.sign_out", {}),
    ]
    (home / "Documents" / "a.txt").write_text("x")
    for name, args in checks:
        verdict = risk(name, args, ctx)
        assert verdict.level == "confirm", (name, args, verdict)
        assert verdict.kind not in SKIPPABLE_KINDS, (name, args, verdict.kind)


def test_a_files_risk_check_that_breaks_still_asks(ctx, monkeypatch):
    monkeypatch.setattr(files, "is_secret_file", lambda p: 1 / 0)
    verdict = risk("files.read", {"path": "Documents\\a.txt"}, ctx)
    assert verdict.level == "confirm" and verdict.kind not in SKIPPABLE_KINDS


def test_with_confirmations_off_writing_and_opening_a_script_still_asks(home, fakes):
    asked: list[dict] = []

    async def confirm(request):
        asked.append(request)
        return False

    settings = SimpleNamespace(skills_enabled=True, confirmations=False, mode="background", command_policy="ask")
    runner = SkillRunner(settings, home=home)

    async def scenario():
        wrote = await runner.call("files.write", {"path": "Desktop\\x.bat", "text": "calc"}, mode="background",
                                  confirm=confirm)
        (home / "Desktop" / "y.bat").write_text("calc")
        opened = await runner.call("files.open", {"path": str(home / "Desktop" / "y.bat")}, mode="background",
                                   confirm=confirm)
        harmless = await runner.call("files.write", {"path": "Desktop\\notes.txt", "text": "hi"},
                                     mode="background", confirm=confirm)
        return wrote, opened, harmless

    wrote, opened, harmless = asyncio.run(scenario())
    assert wrote["status"] == "declined" and opened["status"] == "declined"
    assert [r["skill"] for r in asked] == ["files.write", "files.open"]
    assert not (home / "Desktop" / "x.bat").exists() and fakes == []
    assert harmless["status"] == "done"  # a harmless step is still not asked about


# =========================================================================== H17: code runners behind names


class _Backend:
    def __init__(self, found, program=""):
        self.found, self.program, self.calls = found, program, []

    def resolve(self, name):
        return self.found.get(name.lower())

    def program_of(self, kind, value):
        return self.program

    def open(self, name):
        self.calls.append(("open", name))
        return ActionResult(ok=True, via="shell", detail="Opened")

    def open_with(self, kind, value, file_path):
        self.calls.append(("open_with", kind, value, file_path))


@pytest.fixture
def backend():
    holder: list = []

    def use(b):
        holder.append(apps.set_backend(b))
        return b

    yield use
    for previous in holder:
        apps.set_backend(previous)


def test_interpreters_count_as_shells():
    for name in ("python", "py", "pythonw", "node", "java", "dotnet", "msiexec", "regsvr32", "C:\\Python311\\python.exe",
                 "mshta", "wscript"):
        assert apps.is_system_tool_name(name), name
    for name in ("notepad", "Spotify", "Photos", "Calculator", "look at photos", "Microsoft Word"):
        assert not apps.is_system_tool_name(name), name
    assert apps.resolved_is_system_tool("exe", "C:\\Program Files\\nodejs\\node.exe")
    assert apps.resolved_is_system_tool("aumid", "PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0!Python")


def test_a_shortcut_that_starts_a_shell_is_not_opened_by_another_name(backend, home):
    b = backend(_Backend({"notes": ("shortcut", "C:\\x\\Notes.lnk", "Notes")},
                         program="C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"))
    context = SkillContext(settings=None, home=home)
    res = run("apps.open", {"name": "Notes"}, context)
    assert not res.ok and "powershell" in res.error.lower() and b.calls == []
    (home / "Documents" / "a.txt").write_text("x")
    res = run("apps.open_file_with", {"app": "Notes", "path": "Documents\\a.txt"}, context)
    assert not res.ok and b.calls == []
    b.program = "C:\\Program Files\\Notes\\notes.exe"
    assert run("apps.open", {"name": "Notes"}, context).ok and b.calls == [("open", "Notes")]


def test_open_with_checks_the_resolved_file(ctx, home):
    for raw in ("Downloads\\x.BAT", "Downloads\\x.bat.", "Downloads\\x.bat ", "Downloads\\y.ps1"):
        verdict = risk("apps.open_file_with", {"app": "notepad", "path": raw}, ctx)
        assert (verdict.level, verdict.kind) == ("confirm", "command"), raw
    assert risk("apps.open_file_with", {"app": "notepad", "path": "Documents\\a.txt"}, ctx).level == "safe"


def test_force_quit_checks_every_matched_window(backend):
    from voxling.core.types import WindowInfo

    def win(hwnd, app, title):
        return WindowInfo(hwnd=hwnd, title=title, app=app, pid=1000 + hwnd, rect=(0, 0, 100, 100))

    class Windows(_Backend):
        def __init__(self):
            super().__init__({})
            self.wins = [win(1, "explorerplus", "x"), win(2, "explorer", "y")]

        def windows(self):
            return self.wins

        def foreground(self):
            return None

        def terminate(self, pid):
            self.calls.append(("terminate", pid))
            return True

    b = backend(Windows())
    res = run("apps.force_quit", {"target": "explorer"}, SkillContext(settings=None))
    assert not res.ok and not any(c[0] == "terminate" for c in b.calls)


# =========================================================================== H18: private files inside folders


def _project(home: Path) -> Path:
    project = home / "Documents" / "project"
    (project / ".ssh").mkdir(parents=True)
    (project / "main.py").write_text("print(1)")
    (project / ".env").write_text("API_KEY=secret")
    (project / ".ssh" / "id_rsa").write_text("KEY")
    (project / "docs").mkdir()
    (project / "docs" / "readme.md").write_text("hi")
    return project


def test_zipping_a_folder_leaves_keys_and_passwords_out(ctx, home):
    project = _project(home)
    res = run("files.zip", {"paths": [str(project)]}, ctx)
    assert res.ok and res.data["left_out"] == 2 and "Left out" in res.summary
    names = zipfile.ZipFile(res.data["path"]).namelist()
    assert "project/main.py" in names and "project/docs/readme.md" in names
    assert not any(".env" in n or "id_rsa" in n or ".ssh" in n for n in names)


def test_copying_a_folder_leaves_keys_and_passwords_out(ctx, home):
    project = _project(home)
    res = run("files.copy", {"paths": [str(project)], "to_folder": "Desktop"}, ctx)
    assert res.ok and res.data["left_out"] == 2
    copied = home / "Desktop" / "project"
    assert (copied / "main.py").exists() and (copied / "docs" / "readme.md").exists()
    assert not (copied / ".env").exists() and not (copied / ".ssh").exists()


def _symlink_or_skip(link: Path, target: Path):
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this PC does not allow creating symbolic links")


def test_links_inside_folders_lead_nowhere(ctx, home):
    secrets = home / ".ssh"
    secrets.mkdir()
    (secrets / "id_rsa").write_text("PRIVATE KEY MATERIAL")
    folder = home / "Documents" / "notes"
    folder.mkdir()
    (folder / "plain.txt").write_text("hello")
    _symlink_or_skip(folder / "notes.txt", secrets / "id_rsa")
    found = run("files.find", {"folder": str(folder), "text": "PRIVATE KEY"}, ctx)
    assert found.ok and found.data["count"] == 0
    zipped = run("files.zip", {"paths": [str(folder)]}, ctx)
    assert zipped.ok and "notes/notes.txt" not in zipfile.ZipFile(zipped.data["path"]).namelist()


def test_listing_a_credentials_folder_is_refused(ctx, home):
    (home / ".ssh").mkdir()
    verdict = risk("files.list", {"path": "~\\.ssh"}, ctx)
    assert (verdict.level, verdict.kind) == ("deny", "privacy")
    assert not run("files.list", {"path": "~\\.ssh"}, ctx).ok


def test_unzip_refuses_device_names(ctx, home):
    archive = home / "Downloads" / "a.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("docs/con.txt", "x")
    res = run("files.unzip", {"path": str(archive)}, ctx)
    assert not res.ok and "unsafe path" in res.error


@windows_only
def test_unzip_keeps_the_download_mark(ctx, home):
    archive = home / "Downloads" / "tools.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("setup.exe", b"MZ")
    zone = b"[ZoneTransfer]\r\nZoneId=3\r\n"
    try:
        with open(str(archive) + ":Zone.Identifier", "wb") as f:
            f.write(zone)
    except OSError:
        pytest.skip("this drive has no NTFS streams")
    res = run("files.unzip", {"path": str(archive)}, ctx)
    assert res.ok
    with open(str(home / "Downloads" / "tools" / "setup.exe") + ":Zone.Identifier", "rb") as f:
        assert f.read() == zone


def test_write_risk_checks_the_file_write_creates(home, monkeypatch):
    elsewhere = home / "Desktop"
    (elsewhere / "notes.txt").write_text("old")
    context = SkillContext(settings=None, home=home, active_folder=elsewhere)
    verdict = risk("files.write", {"path": "notes.txt", "text": "x", "overwrite": True}, context)
    # write_file creates Documents\notes.txt; the risk must judge that file, not Desktop's
    assert verdict.level == "safe"


# =========================================================================== H21 and the web row


@pytest.mark.parametrize("url", ["http://localhost:8080/admin", "127.0.0.1:3000", "http://192.168.1.1/",
                                 "http://10.0.0.5/setup", "http://172.16.3.4", "http://169.254.169.254/latest",
                                 "http://[::1]:8000/", "http://router/", "http://nas.local/", "http://0x7f.1/",
                                 "http://2130706433/", "http://printer.lan/", "http://[::ffff:127.0.0.1]/"])
def test_local_addresses_ask_first(ctx, url):
    verdict = risk("web.open", {"url": url}, ctx)
    assert (verdict.level, verdict.kind) == ("confirm", "network"), url


def test_public_addresses_stay_quiet(ctx):
    for url in ("example.com", "https://www.bbc.co.uk/news", "https://8.8.8.8/", "https://cafe.be/menu"):
        assert risk("web.open", {"url": url}, ctx).level == "safe", url


def test_quotes_in_a_web_address_are_refused(ctx):
    for url in ('https://example.com/"--gpu-launcher=calc', "https://example.com/<x>", "https://example.com/a\\b"):
        assert risk("web.open", {"url": url}, ctx).level == "deny", url


# =========================================================================== H28: the known-folder lookup


@windows_only
def test_known_folders_from_many_threads(monkeypatch):
    monkeypatch.setattr(base, "_folder_cache", {})
    results: list = []

    def look():
        for name in base._FOLDER_IDS:
            results.append((name, base._windows_known_folder(name)))

    threads = [threading.Thread(target=look) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert results and all(path is not None and path.is_absolute() for _name, path in results)
    first = dict(results)
    assert all(first[name] == path for name, path in results)
    assert base._folder_api()[0] is not ctypes.windll.shell32.SHGetKnownFolderPath  # its own prototypes


@windows_only
def test_a_failed_lookup_is_not_remembered(monkeypatch):
    monkeypatch.setattr(base, "_folder_cache", {})
    monkeypatch.setattr(base, "_folder_api", lambda: (_ for _ in ()).throw(OSError("busy")))
    assert base._windows_known_folder("Desktop") is None
    assert "Desktop" not in base._folder_cache


# =========================================================================== follow-ups with win/shell.py


def test_apps_open_launches_the_hit_it_checked(backend):
    class Shifty(_Backend):
        """Resolves to Notepad first, to a shell if asked again."""

        def __init__(self):
            super().__init__({})
            self.lookups = 0

        def resolve(self, name):
            self.lookups += 1
            return ("exe", "C:\\Windows\\notepad.exe", "Notepad") if self.lookups == 1 else \
                ("exe", "C:\\Windows\\System32\\cmd.exe", "Command Prompt")

        def open_resolved(self, name, hit):
            self.calls.append(("open_resolved", name, hit))
            return ActionResult(ok=True, via="shell", detail="Opened")

    b = backend(Shifty())
    assert run("apps.open", {"name": "notes app"}, SkillContext(settings=None)).ok
    assert b.calls == [("open_resolved", "notes app", ("exe", "C:\\Windows\\notepad.exe", "Notepad"))]
    assert b.lookups == 1


def test_the_windows_backend_reads_shortcuts_through_the_shell():
    class Shell:
        def shortcut_target(self, lnk):
            return "C:\\Windows\\System32\\cmd.exe" if lnk.endswith("Tools.lnk") else ""

        def open_resolved(self, name, hit, *, activate=True):
            return ActionResult(ok=True, via="shell", detail=f"{hit[0]}:{activate}")

    b = apps.WindowsAppsBackend(shell=Shell())
    assert b.program_of("shortcut", "C:\\x\\Tools.lnk") == "C:\\Windows\\System32\\cmd.exe"
    assert b.program_of("exe", "C:\\x\\Tools.exe") == ""
    assert apps.resolved_is_system_tool("exe", b.program_of("shortcut", "C:\\x\\Tools.lnk"))
    assert b.open_resolved("Tools", ("exe", "C:\\x\\t.exe", "Tools")).detail == "exe:True"
    for aumid in ("Microsoft.WindowsTerminal_8wekyb3d8bbwe!App", "Microsoft.PowerShell_8wekyb3d8bbwe!pwsh"):
        assert apps.resolved_is_system_tool("aumid", aumid), aumid


def test_web_open_allows_only_what_the_shell_opens_quietly(ctx):
    # the shell refuses ms-msdt:, search-ms:, ms-officecmd:, ms-appinstaller: and javascript: links and
    # asks for other schemes and shares; web.open is stricter still: http and https pages only
    for url in ("ms-msdt:/id PCWDiagnostic", "search-ms:query=x", "ms-officecmd:x", "ms-appinstaller:?source=x",
                "javascript:alert(1)", "file://server/share/doc.docm", "ms-settings:privacy", "\\\\server\\share"):
        assert risk("web.open", {"url": url}, ctx).level == "deny", url
