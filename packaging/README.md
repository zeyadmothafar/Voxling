# Building the Windows download

`packaging/build.ps1` turns a checkout into `dist\Voxling-Setup-<version>.exe`, the
file non-technical users download. `packaging/smoke_test.ps1` checks the result
without putting anything on screen.

## Build

You need 64-bit Python 3.11 (the `py` launcher finds it) and
[Inno Setup 6](https://jrsoftware.org/isdl.php). Then, from the repository folder:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File packaging\smoke_test.ps1
```

`build.ps1` makes its own virtual environment in `build\venv` (your `.venv`
is not touched), installs Voxling there the way a user would get it, with every
dependency at the exact version in `requirements/lock.txt` (hashes checked; see
`requirements/README.md`), freezes it
with PyInstaller into `build\dist\Voxling`, and compiles `packaging\voxling.iss`.
The version comes from `pyproject.toml`; `src/voxling/__init__.py` must say the
same (a test checks). `-SkipInstaller` stops after PyInstaller; `-Clean` starts
from a fresh environment; `-InnoSetup <path>\ISCC.exe` points at a portable Inno
Setup. `build\` and `dist\` are ignored by git: never commit what they hold.

Pushing a tag such as `v0.2.0` runs the same two scripts on GitHub Actions
(`.github/workflows/release.yml`) and attaches the installer to a **draft**
release. Nothing is published until someone presses Publish. Nothing is built
either unless Voxling's whole test suite and the translation check pass first
(`.github/workflows/tests.yml`, the same checks every push to `main` and every
pull request get), on the Windows image the installer is built on. Tests that
need what a GitHub runner lacks (Office, a sound device, the real Recycle Bin,
an interactive desktop if there is none) skip and say why in the log;
`VOXLING_TESTS_NO_DESKTOP=1` skips the real-window tests on purpose.

## What is in it

```
%LOCALAPPDATA%\Programs\Voxling\
  Voxling.exe          starts Voxling, no console window (Start menu, desktop, start with Windows)
  voxling-cli.exe      the same program with a console: --doctor, --version, --verbose
  unins000.exe       the uninstaller
  _internal\         Python 3.11, Qt, and the rest
```

The user's data is never in the program folder: settings are in
`%APPDATA%\Voxling`, history, memory and logs in `%LOCALAPPDATA%\Voxling`, keys in
Windows Credential Manager. So installing a new version over an old one keeps
everything, and the uninstaller asks before removing any of it
(`voxling-cli.exe --remove-user-data` does the removing).

## Why PyInstaller, one folder

The choice was between PyInstaller (one folder) and Nuitka (standalone). Voxling
leans on things that are fragile to freeze: PySide6, comtypes (which generates
code at run time), the WinRT projections, sounddevice's PortAudio DLL, numpy
and OpenCV.

- **Reliability first.** PyInstaller runs the real CPython bytecode, so the
  frozen app behaves like the source. Every one of those libraries ships or has
  a maintained PyInstaller hook (the WinRT packages bring their own). Nuitka
  compiles to C: faster in places, but each upgrade of a C-extension-heavy
  dependency is a new chance for a compile or behaviour difference, and a build
  takes far longer (the PyInstaller build takes about five minutes).
- **Start time.** One folder starts straight from disk: about one second to ready in the smoke test. A one-file build would
  unpack about 290 MB to `%TEMP%` at every start, and antivirus software scans
  it each time.
- **Size.** The folder is about 268 MB; Inno Setup's LZMA2 compression makes the
  download about 88 MB (`Voxling-Setup-0.5.0.exe`), and a silent install takes about 10-20 s.
  Unused Qt modules are left out (`voxling.spec`), and so is OpenCV's FFmpeg plugin (41 MB, for
  video files and streams): the camera opens through DirectShow, built into `cv2.pyd`. App
  connections (the MCP SDK, with pywin32, cryptography and starlette) add about 16 MB.
  The biggest single part is still OpenCV's `cv2.pyd` (86 MB), used only for the camera.
  Grabbing frames through Windows' own `MediaCapture` (WinRT, like the voices and OCR) instead
  would remove it; that is a rewrite of `voxling.win.camera`, not a packaging change.
- **Antivirus.** No UPX packing, which trips heuristics.

Nuitka remains an option if start time ever matters more than build simplicity;
nothing in Voxling depends on PyInstaller (`voxling.core.frozen` works with both).

## What had to change for a frozen build

The second audit (C5) found three things that break only once packaged; all are
fixed and pinned by `tests/test_packaging.py`:

1. **Skills vanished.** `skills.load_all()` listed the package folder with
   `pkgutil.iter_modules`, which finds nothing inside an archive. It now uses a
   fixed list, `SKILL_MODULES`, and a test keeps it equal to the folder.
2. **The desktop shortcut failed.** `create_shortcut()` looked for `voxlingw.exe`
   and an icon inside PyInstaller's temporary folder. Installed, it now uses
   `Voxling.exe` for both (`voxling.core.frozen.app_executable()` and `app_icon()`).
   "Start with Windows" also always points at `Voxling.exe`, even when switched on
   from `voxling-cli.exe`.
3. **comtypes wrote into the program folder.** Installed, generated COM wrappers
   now go to `%LOCALAPPDATA%\Voxling\comtypes_gen` (`prepare_comtypes()`, run
   before anything imports `comtypes.client`). They are generated on each PC,
   not shipped, because UIAutomationCore differs between Windows 10 and 11.

Also checked in the frozen build: translations, icons, `LICENSE` and `NOTICE` are
bundled and found (`--doctor` reports "App files"); PortAudio loads; Windows voices and OCR work
through WinRT; the single-instance mutex works, and Setup uses the same mutex to
ask the user to quit Voxling before an upgrade.

## Licences

The download carries other people's work, so it carries their licences too, in
`_internal\voxling\licences` and in Settings > About > Open-source notices:

- `LGPL-3.0.txt`, `GPL-3.0.txt`, `QT-THIRD-PARTY.txt` and `LIBRARIES.txt` are in the
  repository (`src/voxling/licences`). `packaging/qt_notices.py` makes the third one.
- `PACKAGES.txt` is made by every build from the packages in `build\venv`
  (`packaging/licences.py`). The build stops when a package carries no licence text.

Qt and PySide6 are used under the LGPL v3, which lets everyone run Voxling with a Qt
of their own. So the build must stay one folder: in a one-file build nobody could
replace Qt's files. The build also stops when a Qt module comes in that nobody looked
at, because some are offered under the GPL only, and it leaves out PortAudio's files
with Steinberg's ASIO code. How to replace Qt in an installed Voxling is in
[NOTICE](../NOTICE). To build a download with your own PySide6, install it into
`build\venv` after the packages, then run PyInstaller on `voxling.spec` as
`build.ps1` does.

## Code signing

Off until the repository variable `SIGNING_ENABLED` is `true`. The release workflow
then signs with Azure Artifact Signing (`sign.ps1`) and checks the result
(`verify_signatures.ps1`, `smoke_test.ps1 -Signed`). See
[docs/code-signing.md](../docs/code-signing.md) for the setup and what is left to do.
