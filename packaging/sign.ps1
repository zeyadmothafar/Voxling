<#
.SYNOPSIS
  Sign one file with Microsoft's Azure Artifact Signing, from the "Windows installer" workflow.

.DESCRIPTION
  Used only by .github\workflows\release.yml, and only when signing is switched on (docs\code-signing.md).

  sign.ps1 -Prepare   once per build: checks that every setting is there, downloads Microsoft's signing
                      tools (fixed versions, each checked against its SHA-512), and hands build.ps1 the
                      command to sign with (VOXLING_SIGN_COMMAND).
  sign.ps1 <file>     signs that file. build.ps1 calls it for Voxling.exe and voxling-cli.exe; Inno Setup
                      calls it while it compiles, for the uninstaller and then for Setup itself.

  No password or key is stored anywhere. GitHub vouches for the running job with an identity token, and
  Azure accepts it because of the federated credential set up in the portal. That token lasts about five
  minutes and a build takes longer, so each file is signed with a fresh one: signing in once at the start
  (azure/login) would have run out by the time Setup is ready.

  Settings, all from the environment: AZURE_TENANT_ID, AZURE_CLIENT_ID (repository secrets),
  SIGNING_ENDPOINT, SIGNING_ACCOUNT, SIGNING_PROFILE (repository variables).
  Any failure ends with exit code 1, which stops the build. The token itself is never printed.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][string]$File = "",
    [switch]$Prepare
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$ProgressPreference = "SilentlyContinue"  # Windows PowerShell downloads many times slower with the bar shown

# The versions azure/artifact-signing-action v2.0.0 uses. The hashes are nuget.org's own (packageHash).
$Packages = @(
    @{ Id = "microsoft.artifactsigning.client"; Version = "1.0.151"
       Sha512 = "BvPApD/Bxbzj2uf8qBYJ0wPoZYvAySHfrsIMZ2JkMQXy7NdTbQ81Gs71A0n/tOYOIWk3xpKY3YVZ1VtH0jcZhQ==" },
    @{ Id = "microsoft.windows.sdk.buildtools"; Version = "10.0.26100.4188"
       Sha512 = "OkiRhdDr0ngD6+wm0Ezdu1mgV8ZuknXdHwjzeHVZjYSXi9bCkYkq9Ns/X/ab9BoHb+Tq/5/RmXbdNWtC0qHipQ==" }
)
$TimestampUrl = "http://timestamp.acs.microsoft.com"

$Tools = $env:VOXLING_SIGN_TOOLS
if (-not $Tools) {
    if (-not $env:RUNNER_TEMP) { throw "sign.ps1 runs in the GitHub workflow only (see docs\code-signing.md)." }
    $Tools = Join-Path $env:RUNNER_TEMP "voxling-signing"
}
$SignTool = Join-Path $Tools "microsoft.windows.sdk.buildtools\bin\10.0.26100.0\x64\signtool.exe"
$Dlib = Join-Path $Tools "microsoft.artifactsigning.client\bin\x64\Azure.CodeSigning.Dlib.dll"
$Metadata = Join-Path $Tools "metadata.json"

function Assert-Settings {
    $names = @("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "SIGNING_ENDPOINT", "SIGNING_ACCOUNT", "SIGNING_PROFILE")
    $missing = @($names | Where-Object { -not [Environment]::GetEnvironmentVariable($_) })
    if ($missing) {
        throw "Signing is switched on, but these are not set in the repository's Actions settings: $($missing -join ', '). See docs/code-signing.md."
    }
    if ($env:SIGNING_ENDPOINT -notmatch '^https://[a-z0-9-]+\.codesigning\.azure\.net/?$') {
        throw "SIGNING_ENDPOINT must look like https://eus.codesigning.azure.net/ (the address of the account's region)."
    }
    if (-not $env:ACTIONS_ID_TOKEN_REQUEST_URL -or -not $env:ACTIONS_ID_TOKEN_REQUEST_TOKEN) {
        throw "This job may not ask GitHub for an identity token (it needs 'id-token: write')."
    }
}

function Get-IdentityToken {
    $uri = $env:ACTIONS_ID_TOKEN_REQUEST_URL + "&audience=" + [uri]::EscapeDataString("api://AzureADTokenExchange")
    $answer = Invoke-RestMethod -Uri $uri -TimeoutSec 30 -Headers @{ Authorization = "bearer $($env:ACTIONS_ID_TOKEN_REQUEST_TOKEN)" }
    if (-not $answer.value) { throw "GitHub gave no identity token." }
    return $answer.value
}

function Get-Subject([string]$Token) {
    # The middle part of the token: who the job says it is. Only this one public claim is ever shown.
    $part = $Token.Split('.')[1].Replace('-', '+').Replace('_', '/')
    $part += '=' * ((4 - $part.Length % 4) % 4)
    return ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($part)) | ConvertFrom-Json).sub
}

function Install-Package([hashtable]$Package) {
    $id = $Package.Id
    $version = $Package.Version
    $zip = Join-Path $Tools "$id.zip"
    $url = "https://api.nuget.org/v3-flatcontainer/$id/$version/$id.$version.nupkg"
    foreach ($attempt in 1..3) {
        try { Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -TimeoutSec 180; break }
        catch { if ($attempt -eq 3) { throw }; Start-Sleep -Seconds (5 * $attempt) }
    }
    $sha = [Security.Cryptography.SHA512]::Create()
    $stream = [IO.File]::OpenRead($zip)
    try { $hash = [Convert]::ToBase64String($sha.ComputeHash($stream)) } finally { $stream.Dispose(); $sha.Dispose() }
    if ($hash -cne $Package.Sha512) { throw "$id $version is not the file it should be (its SHA-512 differs). Nothing was signed." }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, (Join-Path $Tools $id))
    Remove-Item $zip
}

if ($Prepare) {
    Assert-Settings
    if (Test-Path $Tools) { Remove-Item -Recurse -Force $Tools }
    New-Item -ItemType Directory -Force -Path $Tools | Out-Null
    foreach ($package in $Packages) { Install-Package $package }
    foreach ($need in @($SignTool, $Dlib)) { if (-not (Test-Path $need)) { throw "Missing after unpacking: $need" } }
    # Only the job's own identity may sign: every other way the client knows to sign in is ruled out, so a
    # wrong setting fails at once with a clear message.
    $settings = [ordered]@{
        Endpoint               = $env:SIGNING_ENDPOINT
        CodeSigningAccountName = $env:SIGNING_ACCOUNT
        CertificateProfileName = $env:SIGNING_PROFILE
        ExcludeCredentials     = @("EnvironmentCredential", "ManagedIdentityCredential", "SharedTokenCacheCredential",
            "VisualStudioCredential", "VisualStudioCodeCredential", "AzureCliCredential", "AzurePowerShellCredential",
            "AzureDeveloperCliCredential", "InteractiveBrowserCredential")
    }
    [IO.File]::WriteAllText($Metadata, ($settings | ConvertTo-Json))
    # The federated credential in Azure must have exactly this subject.
    Write-Host "This job signs in to Azure as: $(Get-Subject (Get-IdentityToken))"
    # The same PowerShell this runs in; found on PATH, by cmd.exe and by Inno Setup alike.
    $shell = if ($PSVersionTable.PSEdition -eq "Core") { "pwsh.exe" } else { "powershell.exe" }
    $command = "$shell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$PSCommandPath`" `"{file}`""
    [IO.File]::AppendAllText($env:GITHUB_ENV, "VOXLING_SIGN_TOOLS=$Tools`nVOXLING_SIGN_COMMAND=$command`n")
    Write-Host "Ready to sign."
    exit 0
}

if (-not $File) { throw "Usage: sign.ps1 -Prepare, or sign.ps1 <file>" }
if (-not (Test-Path -LiteralPath $File -PathType Leaf)) { throw "Nothing to sign at $File" }
Assert-Settings
$name = Split-Path -Leaf $File
$tokenFile = Join-Path $Tools ("token-" + [guid]::NewGuid().ToString("N"))
$arguments = @("sign", "/v", "/fd", "SHA256", "/tr", $TimestampUrl, "/td", "SHA256", "/d", "Voxling",
    "/dlib", $Dlib, "/dmdf", $Metadata, $File)
foreach ($attempt in 1..3) {
    $failure = ""
    try {
        [IO.File]::WriteAllText($tokenFile, (Get-IdentityToken))
        $env:AZURE_FEDERATED_TOKEN_FILE = $tokenFile
        # signtool writes to stderr too: judge it by its exit code alone (0 is success; 2 is "with warnings",
        # which counts as a failure here).
        $ErrorActionPreference = "Continue"
        & $SignTool @arguments 2>&1 | ForEach-Object { "$_" }
        if ($LASTEXITCODE -ne 0) { $failure = "signtool ended with exit code $LASTEXITCODE" }
    } catch {
        $failure = "$_"
    } finally {
        $ErrorActionPreference = "Stop"
        if (Test-Path $tokenFile) { Remove-Item -Force $tokenFile }
    }
    if (-not $failure) { Write-Host "Signed $name"; exit 0 }
    Write-Host "Signing ${name}: attempt $attempt of 3 failed ($failure)"
    if ($attempt -lt 3) { Start-Sleep -Seconds (5 * $attempt) }
}
Write-Host "$name could not be signed, so this build stops. See 'When the first signed build fails' in docs/code-signing.md."
exit 1
