<#
.SYNOPSIS
  Build the Windows download: dist\Voxling-Setup-<version>.exe

.DESCRIPTION
  1. Makes a clean virtual environment in build\venv (Python 3.11, 64-bit) and installs into it
     the pinned build tools (packaging\requirements-build.txt) and Voxling's dependencies (the MCP
     SDK among them) at the exact versions its tests passed with, each checked
     against its hash (requirements\lock.txt), then Voxling itself.
  2. Freezes Voxling with PyInstaller (packaging\voxling.spec) into build\dist\Voxling:
     Voxling.exe (no console) and voxling-cli.exe (console) sharing one _internal folder.
  3. Signs both programs when a signing command is configured (docs\code-signing.md).
  4. Compiles packaging\voxling.iss with Inno Setup 6 into dist\Voxling-Setup-<version>.exe.

  The version comes from pyproject.toml. Nothing outside the repository's build\ and dist\
  folders is written, apart from pip's download cache.

.PARAMETER Python
  The Python to build with. Default: "py -3.11" (the Python launcher), else python.exe on PATH.
.PARAMETER InnoSetup
  Path to ISCC.exe. Default: $env:INNO_SETUP, then the usual install folders, then build\tools\innosetup.
.PARAMETER SkipInstaller
  Stop after PyInstaller (no Inno Setup needed).
.PARAMETER Clean
  Delete build\venv first, for a fully fresh build.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [string]$InnoSetup = "",
    [switch]$SkipInstaller,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = Split-Path -Parent $PSScriptRoot
$Build = Join-Path $Root "build"
$Venv = Join-Path $Build "venv"
$VenvPython = Join-Path $Venv "Scripts\python.exe"
$Frozen = Join-Path $Build "dist\Voxling"
$Dist = Join-Path $Root "dist"

function Step([string]$Text) { Write-Host "`n== $Text" -ForegroundColor Cyan }

function Invoke-Checked {
    param([string]$Exe, [string[]]$Arguments)
    # PyInstaller and pip log to stderr. When this script's output is redirected (CI, "*> build.log"),
    # Windows PowerShell 5.1 turns each such line into an error record, which "Stop" would treat as a
    # failure: judge the tool by its exit code alone.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $Exe @Arguments 2>&1 | ForEach-Object { "$_" } }
    finally { $ErrorActionPreference = $previous }
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed with exit code $LASTEXITCODE" }
}

# ---------------------------------------------------------------- version
$Pyproject = Get-Content (Join-Path $Root "pyproject.toml") -Raw
if ($Pyproject -notmatch '(?m)^version\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"') {
    throw "No x.y.z version found in pyproject.toml"
}
$Version = $Matches[1]
Write-Host "Voxling $Version"

# ---------------------------------------------------------------- build environment
Step "Build environment (build\venv)"
if ($Clean -and (Test-Path $Venv)) { Remove-Item -Recurse -Force $Venv }
if (-not (Test-Path $VenvPython)) {
    if ($Python) {
        $parts = $Python -split ' '
        Invoke-Checked $parts[0] (@($parts | Select-Object -Skip 1) + @("-m", "venv", $Venv))
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        Invoke-Checked "py" @("-3.11", "-m", "venv", $Venv)
    } else {
        Invoke-Checked "python" @("-m", "venv", $Venv)
    }
}
$info = & $VenvPython -c "import sys, struct; print(sys.version_info[:2] >= (3, 11) and struct.calcsize('P') == 8)"
if ($info -ne "True") { throw "Voxling builds with 64-bit Python 3.11 or newer. Pass -Python with the right one." }
Invoke-Checked $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "-r", (Join-Path $PSScriptRoot "requirements-build.txt"))
# Voxling's dependencies, the MCP SDK that App connections run on among them, at the
# versions in requirements\lock.txt: exactly what the tests passed with, every file checked against its hash.
Invoke-Checked $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "--require-hashes",
    "-r", (Join-Path $Root "requirements\lock.txt"))
# A regular (not editable) install, so the build sees exactly what a user would get. --no-deps: nothing
# beyond the lock file is fetched.
Invoke-Checked $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "--force-reinstall", "--no-deps", $Root)
Invoke-Checked $VenvPython @("-m", "pip", "check")
Invoke-Checked $VenvPython @("-c", "import mcp, mcp.client.streamable_http, mcp.client.stdio, mcp.client.auth")
# Echo cancellation's WebRTC DLL loads, and the smart voice detector's model is in the package.
Invoke-Checked $VenvPython @("-c", "from voxling.voice.echo import echo_cancel_available, SmartDetector; assert echo_cancel_available(); SmartDetector()")

# ---------------------------------------------------------------- PyInstaller
Step "Freezing with PyInstaller"
$VersionFile = Join-Path $Build "version_info.txt"
$v = $Version.Split('.')
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($($v[0]), $($v[1]), $($v[2]), 0), prodvers=($($v[0]), $($v[1]), $($v[2]), 0),
                    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Voxling contributors'),
      StringStruct('FileDescription', 'Voxling'),
      StringStruct('FileVersion', '$Version'),
      StringStruct('InternalName', 'Voxling'),
      StringStruct('LegalCopyright', 'MIT License'),
      StringStruct('OriginalFilename', 'Voxling.exe'),
      StringStruct('ProductName', 'Voxling'),
      StringStruct('ProductVersion', '$Version')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Path $VersionFile -Encoding ASCII
$env:VOXLING_VERSION_FILE = $VersionFile
Invoke-Checked $VenvPython @("-m", "PyInstaller", "--noconfirm", "--clean",
    "--distpath", (Join-Path $Build "dist"), "--workpath", (Join-Path $Build "work"),
    (Join-Path $PSScriptRoot "voxling.spec"))
foreach ($exe in @("Voxling.exe", "voxling-cli.exe")) {
    if (-not (Test-Path (Join-Path $Frozen $exe))) { throw "PyInstaller did not make $exe" }
}
$frozenMB = [math]::Round(((Get-ChildItem $Frozen -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host "Frozen app: $Frozen ($frozenMB MB)"

# ---------------------------------------------------------------- signing (optional)
# VOXLING_SIGN_COMMAND: a command with {file} where the file goes. The release workflow sets it to
# packaging\sign.ps1 when signing is switched on; on your own PC it can be, for example
#   signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a "{file}"
$SignCommand = $env:VOXLING_SIGN_COMMAND
if (-not $SignCommand) { $SignCommand = $env:VAYKE_SIGN_COMMAND }  # the name it had before Vayke became Voxling
if ($SignCommand) {
    Step "Signing the programs"
    foreach ($exe in @("Voxling.exe", "voxling-cli.exe")) {
        $cmd = $SignCommand.Replace("{file}", (Join-Path $Frozen $exe))
        Invoke-Checked "cmd.exe" @("/c", $cmd)
    }
}

if ($SkipInstaller) { Write-Host "`nSkipped the installer (-SkipInstaller)."; exit 0 }

# ---------------------------------------------------------------- Inno Setup
Step "Building the installer with Inno Setup"
$candidates = @(
    $InnoSetup,
    $env:INNO_SETUP,
    (Join-Path $Build "tools\innosetup\ISCC.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
) | Where-Object { $_ -and (Test-Path $_) }
if (-not $candidates) {
    throw "Inno Setup 6 was not found. Install it from https://jrsoftware.org/isdl.php or pass -InnoSetup <path to ISCC.exe>."
}
$Iscc = @($candidates)[0]
New-Item -ItemType Directory -Force -Path $Dist | Out-Null
$isccArgs = @("/Q", "/DAppVersion=$Version", "/DSourceDir=$Frozen", "/DOutputDir=$Dist")
if ($SignCommand) {
    # Inno Setup signs the uninstaller while it compiles, then Setup itself. In its command, $f is the file it
    # hands over (already in quotes) and $q is a quote: a real quote would not survive the command line.
    $isccArgs += @("/DSignSetup", ("/Svoxlingsign=" + $SignCommand.Replace('"{file}"', '$f').Replace("{file}", '$f').Replace('"', '$q')))
}
$isccArgs += (Join-Path $PSScriptRoot "voxling.iss")
Invoke-Checked $Iscc $isccArgs

$Setup = Join-Path $Dist "Voxling-Setup-$Version.exe"
if (-not (Test-Path $Setup)) { throw "Inno Setup did not make $Setup" }
$setupMB = [math]::Round((Get-Item $Setup).Length / 1MB, 1)
$hash = (Get-FileHash $Setup -Algorithm SHA256).Hash
Set-Content -Path "$Setup.sha256" -Value "$hash  Voxling-Setup-$Version.exe" -Encoding ASCII
Write-Host "`nDone: $Setup ($setupMB MB)`nSHA-256 $hash"
