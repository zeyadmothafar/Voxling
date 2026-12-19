<#
.SYNOPSIS
  Build the Windows download: dist\Vayke-Setup-<version>.exe

.DESCRIPTION
  1. Makes a clean virtual environment in build\venv (Python 3.11, 64-bit) and installs into it
     the pinned build tools (packaging\requirements-build.txt), Vayke's dependencies and its
     "connections" extra (the MCP SDK) at the exact versions its tests passed with, each checked
     against its hash (requirements\lock.txt), then Vayke itself.
  2. Freezes Vayke with PyInstaller (packaging\vayke.spec) into build\dist\Vayke:
     Vayke.exe (no console) and vayke-cli.exe (console) sharing one _internal folder.
  3. Signs both programs when a signing command is configured (docs\code-signing.md).
  4. Compiles packaging\vayke.iss with Inno Setup 6 into dist\Vayke-Setup-<version>.exe.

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
$Frozen = Join-Path $Build "dist\Vayke"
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
Write-Host "Vayke $Version"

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
if ($info -ne "True") { throw "Vayke builds with 64-bit Python 3.11 or newer. Pass -Python with the right one." }
Invoke-Checked $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "-r", (Join-Path $PSScriptRoot "requirements-build.txt"))
# Vayke's dependencies, with the "connections" extra (the MCP SDK that App connections run on), at the
# versions in requirements\lock.txt: exactly what the tests passed with, every file checked against its hash.
Invoke-Checked $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "--require-hashes",
    "-r", (Join-Path $Root "requirements\lock.txt"))
# A regular (not editable) install, so the build sees exactly what a user would get. --no-deps: nothing
# beyond the lock file is fetched.
Invoke-Checked $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "--force-reinstall", "--no-deps", $Root)
Invoke-Checked $VenvPython @("-m", "pip", "check")
Invoke-Checked $VenvPython @("-c", "import mcp, mcp.client.streamable_http, mcp.client.stdio, mcp.client.auth")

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
      StringStruct('CompanyName', 'Vayke contributors'),
      StringStruct('FileDescription', 'Vayke'),
      StringStruct('FileVersion', '$Version'),
      StringStruct('InternalName', 'Vayke'),
      StringStruct('LegalCopyright', 'MIT License'),
      StringStruct('OriginalFilename', 'Vayke.exe'),
      StringStruct('ProductName', 'Vayke'),
      StringStruct('ProductVersion', '$Version')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"@ | Set-Content -Path $VersionFile -Encoding ASCII
$env:VAYKE_VERSION_FILE = $VersionFile
Invoke-Checked $VenvPython @("-m", "PyInstaller", "--noconfirm", "--clean",
    "--distpath", (Join-Path $Build "dist"), "--workpath", (Join-Path $Build "work"),
    (Join-Path $PSScriptRoot "vayke.spec"))
foreach ($exe in @("Vayke.exe", "vayke-cli.exe")) {
    if (-not (Test-Path (Join-Path $Frozen $exe))) { throw "PyInstaller did not make $exe" }
}
$frozenMB = [math]::Round(((Get-ChildItem $Frozen -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host "Frozen app: $Frozen ($frozenMB MB)"

# ---------------------------------------------------------------- signing (optional)
# VAYKE_SIGN_COMMAND: a command with {file} where the file goes, for example
#   signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a "{file}"
$SignCommand = $env:VAYKE_SIGN_COMMAND
if ($SignCommand) {
    Step "Signing the programs"
    foreach ($exe in @("Vayke.exe", "vayke-cli.exe")) {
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
    # Inno Setup signs Setup and its uninstaller; $f is the file it hands over.
    $isccArgs += @("/DSignSetup", ("/Svaykesign=" + $SignCommand.Replace('"{file}"', '$f').Replace("{file}", '$f')))
}
$isccArgs += (Join-Path $PSScriptRoot "vayke.iss")
Invoke-Checked $Iscc $isccArgs

$Setup = Join-Path $Dist "Vayke-Setup-$Version.exe"
if (-not (Test-Path $Setup)) { throw "Inno Setup did not make $Setup" }
$setupMB = [math]::Round((Get-Item $Setup).Length / 1MB, 1)
$hash = (Get-FileHash $Setup -Algorithm SHA256).Hash
Set-Content -Path "$Setup.sha256" -Value "$hash  Vayke-Setup-$Version.exe" -Encoding ASCII
Write-Host "`nDone: $Setup ($setupMB MB)`nSHA-256 $hash"
