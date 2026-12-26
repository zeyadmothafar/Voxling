"""The installed (frozen) build: what must hold when Voxling runs from Voxling.exe instead of Python.

The audit (round 2, C5) found three things that only break once packaged: background skills were
found by listing a folder (empty inside a PyInstaller archive), the desktop shortcut looked for
voxlingw.exe and an icon in PyInstaller's temporary folder, and comtypes wrote generated code into
the install folder. Each is pinned here; the real build is checked by packaging/smoke_test.ps1.
"""
from __future__ import annotations

import re
import sys
import tomllib
import uuid
from pathlib import Path

import httpx
import pytest

import voxling
from voxling.core import frozen, updates, userdata
from voxling.skills import base as skills_base

ROOT = Path(__file__).resolve().parent.parent
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def fake_install(tmp_path, monkeypatch):
    """Pretend to be the installed app: Voxling.exe and voxling-cli.exe in an install folder."""
    folder = tmp_path / "Programs" / "Voxling"
    folder.mkdir(parents=True)
    for name in (frozen.APP_EXE, frozen.CLI_EXE):
        (folder / name).write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder / frozen.CLI_EXE))
    return folder


# --------------------------------------------------------------------------- skills


def test_skill_module_list_matches_the_folder():
    folder = Path(skills_base.__file__).parent
    on_disk = {p.stem for p in folder.glob("*.py") if not p.stem.startswith("_")}
    listed = set(skills_base.SKILL_MODULES)
    assert len(listed) == len(skills_base.SKILL_MODULES), "a module is listed twice"
    assert listed | set(skills_base.NOT_SKILL_MODULES) == on_disk, (
        "add the new skill module to SKILL_MODULES in voxling/skills/base.py "
        f"(missing: {sorted(on_disk - listed - set(skills_base.NOT_SKILL_MODULES))}, "
        f"gone: {sorted(listed - on_disk)})")


def test_loading_skills_does_not_list_a_folder(monkeypatch):
    """Inside a PyInstaller or Nuitka archive pkgutil.iter_modules finds nothing: loading must not need it."""
    import pkgutil

    monkeypatch.setattr(pkgutil, "iter_modules", lambda *a, **k: iter(()))
    monkeypatch.setattr(skills_base, "_loaded", False)
    registry = skills_base.load_all()
    groups = {s.group for s in registry.values()}
    assert set(skills_base.GROUPS) <= groups
    assert not hasattr(skills_base, "pkgutil")


# --------------------------------------------------------------------------- the program and its icon


def test_installed_app_points_at_voxling_exe(fake_install):
    assert frozen.is_frozen()
    assert frozen.install_dir() == fake_install.resolve()
    # Started as voxling-cli.exe (console), shortcuts still get the windowed Voxling.exe.
    assert frozen.app_executable() == fake_install / frozen.APP_EXE
    assert frozen.app_icon() == fake_install / frozen.APP_EXE


def test_from_source_the_icon_is_the_packaged_ico(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    icon = frozen.app_icon()
    assert icon.name == "voxling-app.ico" and icon.is_file()
    assert frozen.install_dir() is None


def test_from_source_without_voxlingw_says_how_to_fix(monkeypatch, tmp_path):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    with pytest.raises(FileNotFoundError, match="pip install -e"):
        frozen.app_executable()


def test_shortcut_of_the_installed_app(fake_install, monkeypatch):
    """No voxlingw.exe and no _MEIPASS: the shortcut starts Voxling.exe and shows the icon inside it."""
    from voxling import app

    monkeypatch.setattr(sys, "_MEIPASS", str(fake_install / "_MEI12345"), raising=False)
    seen = {}

    class Done:
        returncode, stdout, stderr = 0, r"C:\Users\Someone\Desktop\Voxling.lnk", ""

    def fake_run(cmd, **kw):
        seen.update(kw["env"])
        return Done()

    monkeypatch.setattr("subprocess.run", fake_run)
    assert app.create_shortcut().endswith("Voxling.lnk")
    exe = str(fake_install / frozen.APP_EXE)
    assert seen["VOXLING_SHORTCUT_TARGET"] == exe
    assert seen["VOXLING_SHORTCUT_DIR"] == str(fake_install)
    assert seen["VOXLING_SHORTCUT_ICON"] == exe
    assert "_MEI" not in "".join(v for k, v in seen.items() if k.startswith("VOXLING_SHORTCUT"))


def test_start_with_windows_uses_the_windowed_exe(fake_install):
    from voxling.ui import autostart

    assert autostart.command() == f'"{fake_install / frozen.APP_EXE}"'


# --------------------------------------------------------------------------- comtypes


def test_comtypes_code_is_generated_in_local_app_data(tmp_path, monkeypatch):
    import comtypes.client
    import comtypes.gen

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    old_path, old_dir = list(comtypes.gen.__path__), comtypes.client.gen_dir
    try:
        assert frozen.prepare_comtypes(frozen=False) is None
        assert comtypes.client.gen_dir == old_dir, "from source nothing changes"
        target = frozen.prepare_comtypes(frozen=True)
        assert target == tmp_path / "data" / "comtypes_gen" and target.is_dir()
        assert comtypes.client.gen_dir == str(target)
        assert list(comtypes.gen.__path__)[0] == str(target)
        frozen.prepare_comtypes(frozen=True)  # twice is fine
        assert list(comtypes.gen.__path__).count(str(target)) == 1
    finally:
        comtypes.gen.__path__ = old_path
        comtypes.client.gen_dir = old_dir


def test_app_moves_comtypes_before_anything_uses_it():
    text = (ROOT / "src" / "voxling" / "app.py").read_text(encoding="utf-8")
    main = text[text.index("def main("):]
    assert main.index("prepare_comtypes()") < main.index("run_doctor()") < main.index("QApplication(")


# --------------------------------------------------------------------------- versions and build files


def test_one_version_everywhere():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == voxling.__version__
    assert updates.parse_version(voxling.__version__) is not None, "the update check compares x.y.z versions"


def test_packaging_files_agree():
    spec = (ROOT / "packaging" / "voxling.spec").read_text(encoding="utf-8")
    iss = (ROOT / "packaging" / "voxling.iss").read_text(encoding="utf-8")
    build = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8")
    for exe in (frozen.APP_EXE, frozen.CLI_EXE):
        assert exe.removesuffix(".exe") in spec
        assert exe in iss
    # Setup closes a running Voxling before replacing its files: the mutex Voxling holds.
    from voxling import app

    assert f"AppMutex={app._MUTEX_NAME}" in iss
    # App connections ship in the installed app: the MCP SDK is installed (pinned, from the lock file) and bundled.
    assert "requirements\\lock.txt" in build and "--require-hashes" in build and 'collect_submodules("mcp.client")' in spec
    assert "mcp==" in (ROOT / "requirements" / "lock.txt").read_text(encoding="utf-8")
    # OpenCV's FFmpeg plugin (video files, 41 MB) is left out; the camera uses DirectShow.
    assert "opencv_videoio_ffmpeg" in spec
    # Per user, no administrator, into %LOCALAPPDATA%\Programs\Voxling.
    assert "PrivilegesRequired=lowest" in iss and r"{localappdata}\Programs\Voxling" in iss
    # Start with Windows: the same value name and command line the app writes, so the switch agrees.
    from voxling.ui import autostart

    assert autostart.VALUE_NAME in iss and autostart.RUN_KEY in iss
    assert '""{app}\\Voxling.exe""' in iss
    assert "Voxling-Setup-" in build and "pyproject.toml" in build
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "packaging/build.ps1" in workflow and "tags:" in workflow


def test_every_copy_carries_the_licence_and_the_notices():
    """MIT asks that its text travels with every copy: the wheel (pyproject.toml), the frozen app (voxling.spec)
    and Setup, which installs that whole folder (voxling.iss)."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license-files"] == list(frozen.LICENCE_FILES) == ["LICENSE", "NOTICE"]
    spec = (ROOT / "packaging" / "voxling.spec").read_text(encoding="utf-8")
    line = next(x for x in spec.splitlines() if x.startswith("datas +=") and "NOTICE" in x)
    scope = {"ROOT": ROOT, "datas": []}
    exec(line, scope)  # noqa: S102 - the build file's own line, to see which files go where
    assert scope["datas"] == [(str(ROOT / name), "voxling") for name in frozen.LICENCE_FILES]
    assert all(Path(source).is_file() for source, _folder in scope["datas"])
    iss = (ROOT / "packaging" / "voxling.iss").read_text(encoding="utf-8-sig")
    assert re.search(r'^Source: "\{#SourceDir\}\\\*"; DestDir: "\{app\}"; Flags:.*\brecursesubdirs\b', iss, re.M)
    assert not re.search(r"^LicenseFile=", iss, re.M), "no licence page in the setup wizard"
    smoke = (ROOT / "packaging" / "smoke_test.ps1").read_text(encoding="utf-8")
    for name in frozen.LICENCE_FILES:
        assert f'"_internal\\voxling\\{name}"' in smoke, "the smoke test looks for it in the installed app"


def _words(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["LICENSE", "NOTICE"])
def test_licence_text_wherever_voxling_runs(name, tmp_path, monkeypatch):
    import importlib.metadata

    want = _words(ROOT / name)
    assert "Permission is hereby granted" in want
    assert frozen.licence_text(name) == want, "from source: the repository root"

    def no_metadata(_name):
        raise importlib.metadata.PackageNotFoundError(_name)

    # Installed: PyInstaller's _internal\\voxling, where the spec puts them, and no pip metadata.
    package = tmp_path / "Voxling" / "_internal" / "voxling"
    package.mkdir(parents=True)
    (package / name).write_text(want, encoding="utf-8")
    with monkeypatch.context() as m:
        m.setattr(frozen, "__file__", str(package / "core" / "frozen.pyc"))
        m.setattr(importlib.metadata, "distribution", no_metadata)
        assert frozen.licence_text(name) == want
        (package / name).unlink()
        assert frozen.licence_text(name) == "", "a copy that lost it says so, and does not crash"

    # Installed with pip: the wheel's metadata. A stray file two folders up is not Voxling's.
    site = tmp_path / "Lib" / "site-packages"
    info = site / "voxling-9.9.9.dist-info"
    (info / "licenses").mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.4\nName: voxling\nVersion: 9.9.9\n", encoding="utf-8")
    (info / "licenses" / name).write_text(want, encoding="utf-8")
    (tmp_path / "Lib" / name).write_text("another program's", encoding="utf-8")
    monkeypatch.setattr(frozen, "__file__", str(site / "voxling" / "core" / "frozen.py"))
    monkeypatch.syspath_prepend(str(site))
    assert frozen.licence_text(name) == want


def test_doctor_says_when_a_licence_file_is_missing(capsys, monkeypatch):
    from voxling import doctor

    r = doctor._Report()
    doctor._install(r)
    assert r.failed == 0 and "[ ok ] App files: translations, icons and licence files present" in capsys.readouterr().out
    monkeypatch.setattr(frozen, "licence_text", lambda name: "" if name == "NOTICE" else "MIT")
    r = doctor._Report()
    doctor._install(r)
    assert r.failed == 1 and "missing: NOTICE" in capsys.readouterr().out


def _pins(name: str) -> dict[str, tuple[str, int]]:
    """A lock file's pins: name -> (version, how many hashes), following ``-r``."""
    from packaging.utils import canonicalize_name

    text = (ROOT / "requirements" / name).read_text(encoding="utf-8")
    pins: dict[str, tuple[str, int]] = {}
    for line in text.splitlines():
        if line.startswith("-r "):
            pins.update(_pins(line[3:].strip()))
    for m in re.finditer(r"^([A-Za-z0-9._-]+)==(\S+)((?: \\\n    --hash=sha256:[0-9a-f]{64})*)", text, re.M):
        pins[canonicalize_name(m.group(1))] = (m.group(2), m.group(3).count("--hash=sha256:"))
    return pins


def test_lock_files_pin_every_dependency_within_its_bounds():
    """L3: requirements/lock*.txt pin every requirement at a version pyproject.toml allows, each with hashes."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    app, dev = _pins("lock.txt"), _pins("lock-dev.txt")
    assert len(app) > 30 and set(app) <= set(dev)
    for wanted, pins in ((project["dependencies"] + extras["connections"], app), (extras["dev"], dev)):
        for line in wanted:
            req = Requirement(line)
            if req.marker is not None and not req.marker.evaluate({"sys_platform": "win32"}):
                continue  # the lock files are the Windows build's: a macOS-only line is not in them
            name = canonicalize_name(req.name)
            assert name in pins, f"{name} is not pinned"
            assert req.specifier.contains(pins[name][0], prereleases=True), f"{name}=={pins[name][0]} is outside {req}"
    assert all(n >= 1 for _v, n in dev.values()), "every pin carries its hashes"


def test_ci_and_the_build_install_from_the_lock_files():
    tests = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "--require-hashes -r requirements/lock-dev.txt" in tests and "--no-deps -e ." in tests
    build = (ROOT / "packaging" / "build.ps1").read_text(encoding="utf-8")
    assert '"--no-deps", $Root' in build and "[connections]\"" not in build, "nothing installed past the lock file"


def test_build_outputs_are_ignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert "build/" in ignored and "dist/" in ignored


# --------------------------------------------------------------------------- update check


@pytest.mark.parametrize("text, want", [
    ("0.1.0", (0, 1, 0)), ("v1.2", (1, 2, 0)), ("v2", (2, 0, 0)), (" v1.2.3 ", (1, 2, 3)),
    ("1.2.3-beta", None), ("latest", None), ("", None), ("v1.2.3.4", None),
])
def test_parse_version(text, want):
    assert updates.parse_version(text) == want


def test_is_newer_and_due():
    assert updates.is_newer("v0.2.0", "0.1.0") and updates.is_newer("0.10.0", "0.9.9")
    assert not updates.is_newer("v0.1.0", "0.1.0") and not updates.is_newer("0.0.9", "0.1.0")
    assert not updates.is_newer("nightly", "0.1.0")
    day = updates.CHECK_EVERY_S
    assert updates.due(0, 1000)
    assert not updates.due(1000, 1000 + day - 1)
    assert updates.due(1000, 1000 + day)
    assert updates.due(5000, 1000), "a clock set backwards checks again"


def _release(tag="v0.2.0", **extra):
    base = "https://github.com/zeyadmothafar/Voxling/releases"
    release = {
        "tag_name": tag, "html_url": f"{base}/tag/{tag}", "draft": False, "prerelease": False,
        "assets": [
            {"name": "Voxling-0.2.0-source.zip", "browser_download_url": f"{base}/download/{tag}/src.zip"},
            {"name": "Voxling-Setup-0.2.0.exe", "browser_download_url": f"{base}/download/{tag}/Voxling-Setup-0.2.0.exe"},
        ],
    }
    release.update(extra)
    return release


def test_release_offers_the_setup_download():
    found = updates.from_release(_release(), "0.1.0")
    assert found.version == "0.2.0"
    assert found.download_url.endswith("/Voxling-Setup-0.2.0.exe")
    assert found.page_url.endswith("/tag/v0.2.0")
    assert updates.from_release(_release(), "0.2.0") is None
    assert updates.from_release(_release(draft=True), "0.1.0") is None
    assert updates.from_release(_release(prerelease=True), "0.1.0") is None
    assert updates.from_release("not a release", "0.1.0") is None


def test_release_links_never_leave_the_project():
    evil = _release(html_url="https://example.com/phish", assets=[
        {"name": "Voxling-Setup-0.2.0.exe", "browser_download_url": "https://example.com/Voxling-Setup-0.2.0.exe"}])
    found = updates.from_release(evil, "0.1.0")
    assert found.page_url == updates.RELEASES_PAGE
    assert found.download_url == updates.RELEASES_PAGE
    no_setup = updates.from_release(_release(assets=[]), "0.1.0")
    assert no_setup.download_url == no_setup.page_url


def test_check_sends_only_the_version_request():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_release())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        found = updates.check("0.1.0", client=client)
    assert found.version == "0.2.0"
    (request,) = seen
    assert request.method == "GET" and str(request.url) == updates.RELEASES_API
    assert request.content == b""
    assert request.headers["user-agent"] == updates.USER_AGENT
    assert "0.1.0" not in str(request.headers) and "cookie" not in request.headers
    assert "authorization" not in request.headers


@pytest.mark.parametrize("status", [403, 500, 502])
def test_check_failures_raise(status):
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status))) as client:
        with pytest.raises(updates.UpdateCheckError):
            updates.check("0.1.0", client=client)


def test_check_with_no_release_yet_and_offline():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404))) as client:
        assert updates.check("0.1.0", client=client) is None

    def offline(request):
        raise httpx.ConnectError("no network", request=request)

    with httpx.Client(transport=httpx.MockTransport(offline)) as client:
        with pytest.raises(updates.UpdateCheckError):
            updates.check("0.1.0", client=client)


def test_daily_check_only_in_the_installed_app_and_only_when_on(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from voxling.core.config import Settings
    from voxling.ui import updates as ui_updates

    QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    calls = []
    checker = ui_updates.UpdateChecker("0.1.0", fetch=lambda v: calls.append(v) or None)
    monkeypatch.setattr(checker, "check_now", lambda: calls.append("now") or True)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert checker.check_if_due(Settings()) is False, "from source, git pull is the update"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert checker.check_if_due(Settings(check_updates=False)) is False
    assert checker.check_if_due(Settings()) is True
    from voxling.ui import widgets as W

    W.save_ui_state(update_checked_at=1_000_000.0)
    assert checker.check_if_due(Settings(), now=1_000_000.0 + 60) is False, "once a day"
    assert calls == ["now"]


def test_checker_states_and_one_announcement(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from voxling.ui import updates as ui_updates

    QApplication.instance() or QApplication(["voxling-tests", "-platform", "offscreen"])
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    checker = ui_updates.UpdateChecker("0.1.0")
    changes = []
    checker.changed.connect(lambda: changes.append(checker.state))
    newer = updates.from_release(_release(), "0.1.0")
    checker._busy.acquire()
    checker._on_finished(newer, False)
    assert checker.state == "available" and checker.latest == newer
    assert checker.announce_once() == newer
    assert checker.announce_once() is None, "the notification shows once per version"
    checker._busy.acquire()
    checker._on_finished(None, True)
    assert checker.state == "failed" and checker.latest is None
    checker._busy.acquire()
    checker._on_finished(None, False)
    assert checker.state == "current"
    assert changes == ["available", "failed", "current"]


# --------------------------------------------------------------------------- doctor


def test_doctor_explains_a_blocked_microphone():
    from voxling import doctor

    assert doctor._mic_blocked_by_privacy(lambda sub: "Deny" if sub == "" else None)
    assert doctor._mic_blocked_by_privacy(lambda sub: "Deny" if sub == "NonPackaged" else "Allow")
    assert not doctor._mic_blocked_by_privacy(lambda sub: "Allow")
    assert not doctor._mic_blocked_by_privacy(lambda sub: None)

    def broken(sub):
        raise OSError("no registry")

    assert not doctor._mic_blocked_by_privacy(broken)


def test_doctor_office_and_python(capsys, monkeypatch):
    from voxling import doctor

    r = doctor._Report()
    doctor._office(r, has_progid=lambda progid: False)
    out = capsys.readouterr().out
    assert r.warned == 1 and "not installed" in out and "->" in out
    doctor._office(r, has_progid=lambda progid: progid.startswith("Excel"))
    assert "Excel" in capsys.readouterr().out
    monkeypatch.setattr(sys, "version_info", (3, 10, 4))
    r = doctor._Report()
    doctor._python(r)
    out = capsys.readouterr().out
    assert r.failed == 1 and "py -3.11 -m venv .venv" in out


def test_doctor_missing_parts_says_how_to_reinstall(capsys, monkeypatch):
    from voxling import doctor

    monkeypatch.setattr(doctor, "_REQUIRED", (("voxling_no_such_module", "a test part"),))
    r = doctor._Report()
    assert doctor._parts(r) is False
    out = capsys.readouterr().out
    assert "a test part" in out and "pip install -e ." in out
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    doctor._parts(doctor._Report())
    assert "Voxling-Setup" in capsys.readouterr().out


def test_doctor_shows_voice_input_off_as_off_not_failed(capsys):
    from voxling import doctor
    from voxling.core.config import Settings

    for value in ("off", " Off ", "none", "disabled"):
        r = doctor._Report()
        doctor._speech_to_text(r, Settings(stt=value), secrets=None)
        out = capsys.readouterr().out
        assert "[ off] Speech-to-text" in out and "Settings > Voice" in out
        assert r.failed == 0 and r.warned == 0, "a switch the user turned off is not a problem"
    r = doctor._Report()
    from voxling.win.credentials import MemorySecretStore

    doctor._speech_to_text(r, Settings(stt="gemini"), secrets=MemorySecretStore())  # no Google key saved
    out = capsys.readouterr().out
    assert r.failed == 1 and "[FAIL] Speech-to-text" in out, "a voice setting that cannot work still fails"


def test_doctor_reports_app_connections(capsys, monkeypatch):
    from voxling import connections, doctor

    monkeypatch.setattr(connections, "sdk_available", lambda: False)
    r = doctor._Report()
    doctor._connections(r)
    out = capsys.readouterr().out
    assert r.failed == 0 and "[ off] App connections" in out and "Add connections" in out
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    r = doctor._Report()
    doctor._connections(r)
    out = capsys.readouterr().out
    assert r.failed == 1 and "Voxling-Setup" in out, "the installed app ships connections: missing is a fault"


def test_doctor_camera_line_opens_no_camera(capsys, monkeypatch):
    from voxling import doctor
    from voxling.win import camera

    monkeypatch.setattr(camera, "list_cameras", lambda: [(0, "Front"), (1, "Back")])
    monkeypatch.setattr(camera.CameraSource, "open", lambda self: pytest.fail("the doctor never opens a camera"))
    r = doctor._Report()
    doctor._camera(r)
    out = capsys.readouterr().out
    assert r.failed == 0 and "[ ok ] Camera: 2 camera(s) found, none opened" in out

    def missing():
        raise camera.CameraError(camera.NO_OPENCV)

    monkeypatch.setattr(camera, "_load_cv2", missing)
    r = doctor._Report()
    doctor._camera(r)
    assert r.failed == 1 and "[FAIL] Camera" in capsys.readouterr().out


# --------------------------------------------------------------------------- one Voxling at a time


def test_single_instance_names_follow_voxling_home(monkeypatch, tmp_path):
    from voxling.win import instance

    monkeypatch.delenv("VOXLING_HOME", raising=False)
    assert instance.mutex_name() == instance.MUTEX_NAME == r"Local\VoxlingSingleInstance"
    assert instance.event_name() == r"Local\VoxlingShowPanel"
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "a"))
    a = (instance.mutex_name(), instance.event_name())
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "b"))
    b = (instance.mutex_name(), instance.event_name())
    assert a != b and all(name.startswith("Local\\Voxling") for name in a + b)
    assert instance.MUTEX_NAME not in (a[0], b[0]), "a test profile never meets the Voxling the user runs"


@windows_only
def test_second_start_reaches_the_running_voxling(monkeypatch, tmp_path):
    import threading

    from voxling.win import instance

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    assert instance.summon_running() is False, "nothing to reach before a Voxling runs"
    first = instance.SingleInstance()
    assert first.acquire() is True
    summoned = threading.Event()
    calls = []
    try:
        # a second start before the first is listening is kept, not lost
        assert instance.summon_running() is True
        second = instance.SingleInstance()
        assert second.acquire() is False, "the second start sees the first"
        second.close()
        first.listen(lambda: (calls.append(1), summoned.set()))
        assert summoned.wait(5)
        summoned.clear()
        assert instance.summon_running() is True
        assert summoned.wait(5) and len(calls) == 2
    finally:
        first.close()
    assert first._thread is None


def test_app_shows_the_running_voxling_on_a_second_start(monkeypatch, capsys):
    from voxling import app

    monkeypatch.setattr(app, "_setup_logging", lambda verbose: None)
    monkeypatch.setattr(app, "_already_running", lambda: True)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("voxling.core.frozen.prepare_comtypes", lambda: None)
    monkeypatch.setattr("voxling.win.instance.summon_running", lambda: True)
    assert app.main([]) == 0
    assert "its panel is open now" in capsys.readouterr().out
    monkeypatch.setattr("voxling.win.instance.summon_running", lambda: False)
    assert app.main([]) == 0
    assert "system tray" in capsys.readouterr().out


# --------------------------------------------------------------------------- removing the user's data


class _Keys:
    def __init__(self):
        self.cleared = 0

    def delete_all(self):
        self.cleared += 1
        return 2


@windows_only
def test_remove_user_data(tmp_path, monkeypatch):
    import winreg

    home = tmp_path / "home"
    (home / "data" / "runs").mkdir(parents=True)
    (home / "settings.json").write_text("{}", encoding="utf-8")
    (home / "ui_state.json").write_text("{}", encoding="utf-8")
    (home / "data" / "voxling-memory.json").write_text("{}", encoding="utf-8")
    (home / "unrelated.txt").write_text("keep me", encoding="utf-8")
    monkeypatch.setenv("VOXLING_HOME", str(home))
    parent = rf"Software\VoxlingTests-{uuid.uuid4().hex}"
    run_key = parent + r"\Run"
    from voxling.ui import autostart

    keys = _Keys()
    try:
        assert autostart.set_enabled(True, run_key)
        assert userdata.remove_user_data(secrets=keys, autostart_key=run_key) == []
        assert keys.cleared == 1
        assert autostart.current_command(run_key) is None
        assert sorted(p.name for p in home.iterdir()) == ["unrelated.txt"]
        assert userdata.remove_user_data(secrets=keys, autostart_key=run_key) == [], "twice is fine"
    finally:
        for path in (run_key, parent):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            except OSError:
                pass


@windows_only
def test_credential_store_lists_and_removes_only_its_own_keys():
    from voxling.win.credentials import CredentialStore

    tag = uuid.uuid4().hex[:8]
    prefix = f"VoxlingTest{tag}:"
    mine, other = CredentialStore(prefix=prefix), CredentialStore(prefix=f"VoxlingOther{tag}:")
    try:
        assert mine.targets() == []
        mine.set("gemini", "one")
        mine.set("openai", "two")
        other.set("gemini", "keep")
        assert sorted(mine.targets()) == [prefix + "gemini", prefix + "openai"]
        assert other.targets() == [f"VoxlingOther{tag}:gemini"]
        assert mine.delete_all() == 2
        assert mine.targets() == [] and mine.get("gemini") is None
        assert other.get("gemini") == "keep", "another prefix is not Voxling's"
    finally:
        for store in (mine, other):
            for name in ("gemini", "openai"):
                store.delete(name)


def test_remove_user_data_flag_runs_before_logging(monkeypatch):
    from voxling import app

    called = []
    monkeypatch.setattr(app, "_setup_logging", lambda verbose: called.append("logging"))
    monkeypatch.setattr(app, "_already_running", lambda: False)
    monkeypatch.setattr("voxling.core.userdata.remove_user_data", lambda: called.append("removed") or [])
    assert app.main(["--remove-user-data"]) == 0
    assert called == ["removed"]


def test_readme_routes():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Download for Windows" in readme and "Run from source" in readme
    assert "py -3.11 -m venv .venv" in readme and "pip install -e ." in readme
    assert re.search(r"voxling --doctor", readme)
    licence = readme[readme.index("## Licence\n"):]
    assert "(LICENSE)" in licence and "(NOTICE)" in licence
