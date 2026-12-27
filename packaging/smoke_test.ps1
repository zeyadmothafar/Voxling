<#
.SYNOPSIS
  Check a built Voxling without showing anything on screen: the frozen programs, then the installer.

.DESCRIPTION
  Frozen app (build\dist\Voxling):
    * voxling-cli.exe --version and Voxling.exe --version
    * voxling-cli.exe --doctor on a throwaway profile (practice model, no key, no network)
    * Voxling.exe started headless (Qt offscreen, practice model, practice mode, no spoken replies)
      on a fresh profile: it must open setup, load the background skills, run the practice
      request and quit by itself. Run twice to time the first and a later start.
    * Voxling.exe started again while a headless Voxling runs on a test profile: the second quits and
      the first shows its panel (offscreen: nothing appears on screen)
    * App connections (the MCP SDK) and the camera's OpenCV load; OpenCV's FFmpeg plugin is left out
    * nothing was written into the program folder (comtypes code goes to the profile)
  Installer (dist\Voxling-Setup-<version>.exe), unless -SkipInstaller:
    * silent install into a temporary folder: no shortcuts, no start with Windows, no launch
    * the files and the uninstall entry are there; the installed voxling-cli.exe answers
    * with -Signed (the release workflow, when signing is on): the installed programs and the uninstaller,
      which only exists once Setup has run, are properly signed
    * silent uninstall; then no files, no uninstall entry, no shortcut and no Run value remain

  Every profile and install folder is under -Work (default: %TEMP%\voxling-smoke), deleted at the end.
  Your own settings, history, keys and any Voxling you run are not touched.
#>
[CmdletBinding()]
param(
    [string]$Frozen = "",
    [string]$Setup = "",
    [string]$Work = "",
    [switch]$SkipInstaller,
    [switch]$Signed
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$Root = Split-Path -Parent $PSScriptRoot
if (-not $Frozen) { $Frozen = Join-Path $Root "build\dist\Voxling" }
if (-not $Work) { $Work = Join-Path $env:TEMP "voxling-smoke" }
$AppId = "{5BF65AFF-2721-4C91-B5CE-6EF35D2FCFC8}_is1"
$UninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppId"
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$failures = New-Object System.Collections.Generic.List[string]

function Check([bool]$Ok, [string]$What) {
    if ($Ok) { Write-Host "  [ ok ] $What" -ForegroundColor Green }
    else { Write-Host "  [FAIL] $What" -ForegroundColor Red; $failures.Add($What) }
}

function New-Profile([string]$Name, [hashtable]$Settings) {
    $dir = Join-Path $Work $Name
    if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    if ($Settings) { $Settings | ConvertTo-Json | Set-Content -Path (Join-Path $dir "settings.json") -Encoding ASCII }
    return $dir
}

function Invoke-Captured([string]$Exe, [string[]]$Arguments, [hashtable]$Env, [int]$TimeoutS = 120) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $psi.Arguments = ($Arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    if ($Env) { foreach ($k in $Env.Keys) { $psi.EnvironmentVariables[$k] = $Env[$k] } }
    $p = [System.Diagnostics.Process]::Start($psi)
    $out = $p.StandardOutput.ReadToEndAsync()
    $err = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutS * 1000)) { $p.Kill(); throw "$Exe did not finish within $TimeoutS s" }
    $p.WaitForExit()
    return [pscustomobject]@{ Code = $p.ExitCode; Out = $out.Result; Err = $err.Result }
}

function Start-Hidden([string]$Exe, [string[]]$Arguments, [hashtable]$Env) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $psi.Arguments = ($Arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    if ($Env) { foreach ($k in $Env.Keys) { $psi.EnvironmentVariables[$k] = $Env[$k] } }
    return [System.Diagnostics.Process]::Start($psi)
}

function Wait-Log([string]$Path, [string]$Pattern, [int]$TimeoutS) {
    $deadline = (Get-Date).AddSeconds($TimeoutS)
    while ((Get-Date) -lt $deadline) {
        $text = Get-Content $Path -Raw -ErrorAction SilentlyContinue
        if ($text -and $text -match $Pattern) { return $true }
        Start-Sleep -Milliseconds 250
    }
    return $false
}

function Get-ProgramFiles([string]$Dir) {
    Get-ChildItem $Dir -Recurse -File | ForEach-Object { $_.FullName.Substring($Dir.Length) } | Sort-Object
}

New-Item -ItemType Directory -Force -Path $Work | Out-Null
$Cli = Join-Path $Frozen "voxling-cli.exe"
$App = Join-Path $Frozen "Voxling.exe"
$Version = ((Get-Content (Join-Path $Root "pyproject.toml") -Raw) | Select-String '(?m)^version\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value

# ===================================================================== frozen app
Write-Host "`nFrozen app: $Frozen"
$before = Get-ProgramFiles $Frozen
$quiet = @{ provider = "demo:"; stt = "off"; tts = "off"; tts_enabled = $false; check_updates = $false;
            companion_enabled = $false; live_captions = $false }

$r = Invoke-Captured $Cli @("--version")
Check ($r.Code -eq 0 -and $r.Out.Trim() -eq "Voxling $Version") "voxling-cli.exe --version says 'Voxling $Version' ($($r.Out.Trim()))"
$r = Invoke-Captured $App @("--version")
Check ($r.Code -eq 0) "Voxling.exe --version exits cleanly (windowed; output: '$($r.Out.Trim())')"

$home1 = New-Profile "doctor" ($quiet + @{ onboarded = $true })
$sw = [Diagnostics.Stopwatch]::StartNew()
$r = Invoke-Captured $Cli @("--doctor") @{ VOXLING_HOME = $home1 } 180
$sw.Stop()
Set-Content -Path (Join-Path $Work "doctor.txt") -Value $r.Out -Encoding UTF8
Write-Host ($r.Out -split "`n" | ForEach-Object { "      $_" } | Out-String)
$needed = @("Required parts: all present", "App files: translations, icons and licence files present",
            "Accessibility (UI Automation):", "Sound library:", "Safety gate:", "Service and key: trying Voxling without a key",
            "Windows app code: generated in", "App connections: available (MCP ", "Camera:",
            "Echo cancellation: WebRTC audio processing loads", "Smart voice detection: speech model present")
# Windows voices and OCR languages are part of a desktop Windows, not of a CI server image.
$desktopOnly = @("Spoken replies:", "Reading text on screen:")
if (-not $env:CI) { $needed += $desktopOnly }
foreach ($line in $needed) {
    Check ($r.Out -match [regex]::Escape("[ ok ] $line")) "doctor: $line"
}
# The profile turns voice input off: that is the user's choice, shown as "off", never as a failure.
Check ($r.Out -match [regex]::Escape("[ off] Speech-to-text")) "doctor: voice input turned off shows as off"
Check (-not ($r.Out -match [regex]::Escape("[FAIL] Speech-to-text"))) "doctor: voice input turned off is not a failure"
$ffmpeg = @(Get-ChildItem $Frozen -Recurse -File -Filter "opencv_videoio_ffmpeg*")
Check ($ffmpeg.Count -eq 0) "OpenCV's FFmpeg plugin is left out (the camera uses DirectShow)"
$gen = Join-Path $home1 "data\comtypes_gen"
Check ((Test-Path $gen) -and @(Get-ChildItem $gen -Filter *.py).Count -gt 0) "comtypes wrote its generated code to the profile ($gen)"

$times = @()
foreach ($run in 1..2) {
    $profileName = "first-start-$run"
    # Run 1 is a new user (setup not done yet); both stay silent: no spoken replies, no update check.
    $home2 = New-Profile $profileName $(if ($run -eq 1) { $quiet } else { $quiet + @{ onboarded = $true } })
    $t0 = Get-Date
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-Captured $App @("--provider", "demo:", "--mode", "dry-run", "--ask", "practice", "--exit-when-idle",
                                "--allow-multiple") @{ VOXLING_HOME = $home2; QT_QPA_PLATFORM = "offscreen"; VOXLING_NO_GPU = "1" } 180
    $sw.Stop()
    $log = Get-Content (Join-Path $home2 "data\voxling.log") -Raw -ErrorAction SilentlyContinue
    if (-not $log) { $log = "" }
    Set-Content -Path (Join-Path $Work "$profileName.log") -Value $log -Encoding UTF8
    Check ($r.Code -eq 0) "headless run $run exits by itself with code 0 (code $($r.Code), $([math]::Round($sw.Elapsed.TotalSeconds, 1)) s)"
    $m = [regex]::Match($log, "background skills: (\d+) loaded")
    Check ($m.Success -and [int]$m.Groups[1].Value -ge 90) "headless run ${run}: background skills loaded ($(if ($m.Success) { $m.Groups[1].Value } else { 'none' }))"
    Check (-not ($log -match "skill module \S+ could not be loaded")) "headless run ${run}: every skill module imported"
    Check ($log -match "Voxling $([regex]::Escape($Version)) started") "headless run ${run}: started"
    if ($run -eq 1) { Check ($log -match "first start: opening setup") "a fresh profile opens setup first" }
    Check (-not ($log -match "Traceback")) "headless run ${run}: no Python traceback in the log"
    # Start time: from launching Voxling.exe to its "started" log line (windows and tray are ready by then).
    $start = [regex]::Match($log, "(?m)^(\S+ \S+) INFO voxling\.app: Voxling .* started")
    if ($start.Success) {
        $ready = [datetime]::ParseExact($start.Groups[1].Value, "yyyy-MM-dd HH:mm:ss,fff", $null)
        $times += [math]::Round(($ready - $t0).TotalSeconds, 2)
    }
}
Write-Host "  start times (launch to ready): $($times -join ' s, ') s"

# Second start: Voxling.exe started again while it runs shows the running one's panel and quits.
# Both runs use a test profile (VOXLING_HOME), so they never reach a Voxling you are running yourself.
$home3 = New-Profile "second-start" ($quiet + @{ onboarded = $true })
$headless = @{ VOXLING_HOME = $home3; QT_QPA_PLATFORM = "offscreen"; VOXLING_NO_GPU = "1" }
$log3 = Join-Path $home3 "data\voxling.log"
$first = Start-Hidden $App @("--provider", "demo:", "--mode", "dry-run") $headless
try {
    Check (Wait-Log $log3 "Voxling \S+ started" 90) "second start: the first Voxling started"
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-Captured $App @() $headless 30
    $sw.Stop()
    Check ($r.Code -eq 0) "second start: the second Voxling.exe quits by itself (code $($r.Code), $([math]::Round($sw.Elapsed.TotalSeconds, 2)) s)"
    Check (Wait-Log $log3 "second start: showing the panel" 10) "second start: the running Voxling shows its panel"
    Check (-not $first.HasExited) "second start: the first Voxling keeps running"
} finally {
    if (-not $first.HasExited) { $first.Kill(); $first.WaitForExit(10000) | Out-Null }
}
$log = Get-Content $log3 -Raw -ErrorAction SilentlyContinue
Set-Content -Path (Join-Path $Work "second-start.log") -Value $log -Encoding UTF8
Check (-not ($log -match "Traceback")) "second start: no Python traceback in the log"

$after = Get-ProgramFiles $Frozen
$added = @(Compare-Object $before $after | Where-Object SideIndicator -eq "=>" | ForEach-Object InputObject)
Check ($added.Count -eq 0) "nothing was written into the program folder$(if ($added) { ': ' + ($added -join ', ') })"

# ===================================================================== installer
if (-not $SkipInstaller) {
    if (-not $Setup) { $Setup = Join-Path $Root "dist\Voxling-Setup-$Version.exe" }
    # Setup will not install while a Voxling runs (AppMutex in voxling.iss); run silently it just gives up.
    # Any Voxling counts, also one started from source, so say so instead of failing every check below.
    # A Vayke (Voxling's old name, 0.4.0 and older) counts too.
    foreach ($mutex in @("Local\VoxlingSingleInstance", "Local\VaykeSingleInstance")) {
        $running = $null
        if ([System.Threading.Mutex]::TryOpenExisting($mutex, [ref]$running)) {
            $running.Dispose()
            Check $false "no Voxling or Vayke running (Setup refuses to install while one runs: quit it from its tray icon, or pass -SkipInstaller)"
            Write-Host ""
            Write-Host "$($failures.Count) check(s) failed. Logs and profiles: $Work" -ForegroundColor Red
            exit 1
        }
    }
    Write-Host "`nInstaller: $Setup ($([math]::Round((Get-Item $Setup).Length / 1MB, 1)) MB)"
    # The same AppId as an installed Voxling or Vayke: installing over it would upgrade the real one (and,
    # for a Vayke, remove its program folder and replace its shortcuts). Stop instead.
    if (Test-Path $UninstallKey) {
        Check $false "no Voxling or Vayke installed by Setup before the test (uninstall it, or pass -SkipInstaller)"
        Write-Host ""
        Write-Host "$($failures.Count) check(s) failed. Logs and profiles: $Work" -ForegroundColor Red
        exit 1
    }
    $desktop = [Environment]::GetFolderPath("Desktop")
    $programs = [Environment]::GetFolderPath("Programs")
    $links = @((Join-Path $desktop "Voxling.lnk"), (Join-Path $programs "Voxling.lnk"), (Join-Path $programs "Voxling\Voxling.lnk"))
    $linksBefore = @($links | Where-Object { Test-Path $_ })
    $runBefore = (Get-ItemProperty $RunKey -Name Voxling -ErrorAction SilentlyContinue)
    $runBefore = if ($runBefore) { $runBefore.Voxling } else { $null }

    $dir = Join-Path $Work "install\Voxling"
    if (Test-Path (Split-Path $dir)) { Remove-Item -Recurse -Force (Split-Path $dir) }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $p = Start-Process -FilePath $Setup -PassThru -Wait -ArgumentList @(
        "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOICONS", "/MERGETASKS=!desktopicon,!autostart",
        "/DIR=`"$dir`"", "/LOG=`"$(Join-Path $Work 'setup.log')`"")
    $sw.Stop()
    Check ($p.ExitCode -eq 0) "silent install finished (exit $($p.ExitCode), $([math]::Round($sw.Elapsed.TotalSeconds, 1)) s)"
    foreach ($f in @("Voxling.exe", "voxling-cli.exe", "unins000.exe", "_internal\voxling\ui\locales\ar.json", "_internal\voxling\ui\assets\voxling-app.ico",
                     "_internal\voxling\ui\assets\fonts\Tajawal-Regular.ttf", "_internal\voxling\ui\assets\fonts\Tajawal-Medium.ttf",
                     "_internal\voxling\ui\assets\fonts\Tajawal-Bold.ttf", "_internal\voxling\ui\assets\fonts\OFL.txt",
                     "_internal\voxling\LICENSE", "_internal\voxling\NOTICE",
                     "_internal\voxling\licences\LGPL-3.0.txt", "_internal\voxling\licences\GPL-3.0.txt",
                     "_internal\voxling\licences\QT-THIRD-PARTY.txt", "_internal\voxling\licences\LIBRARIES.txt",
                     "_internal\voxling\licences\PACKAGES.txt",
                     # Qt in files of its own, which its user may replace (NOTICE, "Using your own Qt")
                     "_internal\PySide6\Qt6Core.dll", "_internal\shiboken6\shiboken6.abi3.dll")) {
        Check (Test-Path (Join-Path $dir $f)) "installed: $f"
    }
    $asio = @(Get-ChildItem -Path $dir -Recurse -Filter "*asio*.dll")
    Check ($asio.Count -eq 0) "installed: no PortAudio file with ASIO code"
    foreach ($f in @("LICENSE", "NOTICE")) {
        $copy = Join-Path $dir "_internal\voxling\$f"
        Check ((Test-Path $copy) -and (Get-FileHash $copy).Hash -eq (Get-FileHash (Join-Path $Root $f)).Hash) "installed: $f is the repository's, unchanged"
    }
    if ($Signed) {
        $what = "installed: the programs and the uninstaller are signed"
        try {
            & (Join-Path $PSScriptRoot "verify_signatures.ps1") -Path @("Voxling.exe", "voxling-cli.exe", "unins000.exe" | ForEach-Object { Join-Path $dir $_ })
            Check $true $what
        } catch { Check $false "$what ($_)" }
    }
    $entry = Get-ItemProperty $UninstallKey -ErrorAction SilentlyContinue
    Check ($null -ne $entry -and $entry.DisplayVersion -eq $Version) "uninstall entry for Voxling $Version"
    $linksNow = @($links | Where-Object { Test-Path $_ })
    Check ($linksNow.Count -eq $linksBefore.Count) "no shortcut was made"
    $runNow = (Get-ItemProperty $RunKey -Name Voxling -ErrorAction SilentlyContinue)
    Check (($(if ($runNow) { $runNow.Voxling } else { $null })) -eq $runBefore) "start with Windows unchanged"
    $r = Invoke-Captured (Join-Path $dir "voxling-cli.exe") @("--version")
    Check ($r.Out.Trim() -eq "Voxling $Version") "the installed voxling-cli.exe answers"

    # The uninstaller copies itself to %TEMP% and returns at once: wait for the entry and files to go.
    $p = Start-Process -FilePath (Join-Path $dir "unins000.exe") -PassThru -Wait -ArgumentList @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    $deadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $deadline -and ((Test-Path $UninstallKey) -or (Test-Path (Join-Path $dir "Voxling.exe")))) { Start-Sleep -Milliseconds 500 }
    Start-Sleep -Seconds 2
    Check (-not (Test-Path $UninstallKey)) "uninstall entry removed"
    $left = @(if (Test-Path $dir) { Get-ChildItem $dir -Recurse -Force })
    Check ($left.Count -eq 0) "no files left in the install folder$(if ($left) { ': ' + (($left | Select-Object -First 5 | ForEach-Object Name) -join ', ') })"
    Check (-not (Test-Path $dir)) "install folder removed"
    $linksNow = @($links | Where-Object { Test-Path $_ })
    Check ($linksNow.Count -eq $linksBefore.Count) "no shortcut left"
    $runNow = (Get-ItemProperty $RunKey -Name Voxling -ErrorAction SilentlyContinue)
    Check (($(if ($runNow) { $runNow.Voxling } else { $null })) -eq $runBefore) "start with Windows left as it was"
}

Write-Host ""
if ($failures.Count) {
    Write-Host "$($failures.Count) check(s) failed. Logs and profiles: $Work" -ForegroundColor Red
    exit 1
}
Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
Write-Host "All checks passed." -ForegroundColor Green
exit 0
