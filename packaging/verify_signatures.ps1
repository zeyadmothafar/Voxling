<#
.SYNOPSIS
  Check that files are signed the way a release must be; stop with an error when one is not.

.DESCRIPTION
  Every file must carry a signature of its own that Windows trusts (the check "signtool verify /pa" makes),
  with a timestamp, because the signing certificates last three days and only the timestamp keeps a
  signature good after that. All files must name the same publisher, which is printed.

.PARAMETER Path
  The files to check.
.PARAMETER Checksum
  A .sha256 file that must match the file beside it (the same name without .sha256). It proves the
  checksum was taken after signing: signing changes the file.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string[]]$Path,
    [string]$Checksum = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$bad = New-Object System.Collections.Generic.List[string]
$subjects = New-Object System.Collections.Generic.List[string]

foreach ($file in $Path) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { $bad.Add("${file}: not found"); continue }
    $signature = Get-AuthenticodeSignature -LiteralPath $file
    $problem = ""
    if ($signature.Status -ne "Valid") { $problem = "signature $($signature.Status): $($signature.StatusMessage)" }
    elseif ($signature.SignatureType -ne "Authenticode") { $problem = "no signature of its own ($($signature.SignatureType))" }
    elseif (-not $signature.TimeStamperCertificate) { $problem = "no timestamp" }
    if ($problem) { $bad.Add("${file}: $problem"); continue }
    $subjects.Add($signature.SignerCertificate.Subject)
    Write-Host "  [ ok ] signed and timestamped: $file"
}

$publishers = @($subjects | Sort-Object -Unique)
if ($publishers.Count -gt 1) { $bad.Add("signed by different publishers: $($publishers -join ' | ')") }

if ($Checksum) {
    $target = $Checksum -replace '\.sha256$', ''
    $want = ((Get-Content -LiteralPath $Checksum -Raw) -split '\s+')[0]
    if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -eq $want) { Write-Host "  [ ok ] the checksum matches the signed file" }
    else { $bad.Add("${Checksum}: does not match the signed file") }
}

if ($bad.Count) {
    foreach ($line in $bad) { Write-Host "  [FAIL] $line" }
    throw "$($bad.Count) signature check(s) failed: nothing may be released from this build."
}
Write-Host "Signed by: $($publishers[0])"
if ($Checksum -and $env:GITHUB_STEP_SUMMARY) {  # the check of the release itself: once on the run's page
    [IO.File]::AppendAllText($env:GITHUB_STEP_SUMMARY, "Signed by: ``$($publishers[0])```n`n")
}
