"""Signing the Windows download: the release workflow and its scripts keep their promises.

Text only: nothing is signed, built or fetched here. What it guards: signing stays off until it is switched on,
everything first-party is signed (the uninstaller too), a bad signature stops the release, the checksum is of
the signed file, and no secret can reach the log. See docs/code-signing.md.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GATE = ("vars.SIGNING_ENABLED == 'true' && "
        "(startsWith(github.ref, 'refs/tags/v') || github.event_name == 'workflow_dispatch')")
SECRETS = ("AZURE_TENANT_ID", "AZURE_CLIENT_ID")
VARIABLES = ("SIGNING_ENDPOINT", "SIGNING_ACCOUNT", "SIGNING_PROFILE")


def _read(*parts: str) -> str:
    return ROOT.joinpath(*parts).read_text(encoding="utf-8-sig")


WORKFLOW = _read(".github", "workflows", "release.yml")
SIGN = _read("packaging", "sign.ps1")
VERIFY = _read("packaging", "verify_signatures.ps1")
BUILD = _read("packaging", "build.ps1")
SMOKE = _read("packaging", "smoke_test.ps1")
ISS = _read("packaging", "voxling.iss")
DOC = _read("docs", "code-signing.md")


def _steps() -> list[str]:
    """The build job's steps, in order, each as its text."""
    job = WORKFLOW[WORKFLOW.index("\n  build:"):]
    return re.split(r"\n(?=      - )", job[job.index("\n    steps:"):])[1:]


def _step(text: str) -> tuple[int, str]:
    found = [(i, s) for i, s in enumerate(_steps()) if text in s]
    assert len(found) == 1, f"one step with {text!r}, found {len(found)}"
    return found[0]


def _code(script: str) -> str:
    """A PowerShell script without its comments."""
    return re.sub(r"(?m)(^|\s)#(?!>).*$", "", re.sub(r"<#.*?#>", "", script, flags=re.S))


# --------------------------------------------------------------------------- the gate


def test_signing_is_off_until_the_variable_says_true():
    assert f"\n      SIGN: ${{{{ {GATE} }}}}\n" in WORKFLOW
    assert f"\n    environment: ${{{{ ({GATE}) && 'release' || '' }}}}\n" in WORKFLOW, "no environment when off"
    for call in ("sign.ps1 -Prepare", "verify_signatures.ps1"):
        _i, step = _step(call)
        assert "\n        if: env.SIGN == 'true'\n" in step, call
    _i, smoke = _step("smoke_test.ps1")
    assert "-Signed:($env:SIGN -eq 'true')" in smoke and "\n        if:" not in smoke, "the smoke test always runs"


def test_signing_settings_reach_only_gated_steps():
    for name in SECRETS + VARIABLES:
        source = "secrets" if name in SECRETS else "vars"
        uses = 0
        for step in _steps():
            gated = "\n        if: env.SIGN == 'true'\n" in step
            for line in (x.strip() for x in step.splitlines() if f"{source}.{name}" in x):
                uses += 1
                assert gated or line == f"{name}: ${{{{ env.SIGN == 'true' && {source}.{name} || '' }}}}", line
        assert uses == WORKFLOW.count(f"{source}.{name}") > 0, f"{name} is read by the build job's steps only"
    # build.ps1 signs when it is given a command, and in the workflow only sign.ps1 -Prepare gives it one.
    assert "VOXLING_SIGN_COMMAND:" not in WORKFLOW and "SIGN_COMMAND }}" not in WORKFLOW
    assert "VOXLING_SIGN_COMMAND=$command" in SIGN
    assert "if ($SignCommand) {" in BUILD


def test_no_pull_request_can_start_the_release_workflow():
    triggers = WORKFLOW[WORKFLOW.index("\non:"):WORKFLOW.index("\npermissions:")]
    assert re.findall(r"(?m)^  (\w+):", triggers) == ["push", "workflow_dispatch"]
    assert 'tags: ["v*.*.*"]' in triggers and "branches" not in triggers
    # Only the build job may ask for an identity token; the tests, which other workflows share, may not.
    assert WORKFLOW.count("id-token: write") == 1
    assert WORKFLOW.index("id-token: write") > WORKFLOW.index("\n  build:")
    assert "id-token" not in _read(".github", "workflows", "tests.yml")


def test_every_action_in_the_release_job_is_pinned_to_a_commit():
    uses = re.findall(r"(?m)^\s*(?:- )?uses:\s*(.+)$", WORKFLOW)
    outside = [u for u in uses if not u.startswith("./")]
    assert len(outside) >= 3
    for use in outside:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}\s+# v\d+\.\d+\.\d+", use.strip()), use


# --------------------------------------------------------------------------- what is signed, and in which order


def test_both_programs_are_signed_before_they_are_packed():
    signing = BUILD.index('Step "Signing the programs"')
    assert signing < BUILD.index('Step "Building the installer with Inno Setup"')
    assert 'foreach ($exe in @("Voxling.exe", "voxling-cli.exe"))' in BUILD[signing:signing + 200]
    built = set(re.findall(r'EXE\(pyz, .*?name="([^"]+)"', _read("packaging", "voxling.spec")))
    assert built == {"Voxling", "voxling-cli"}, "a new program must be signed and checked too"


def test_inno_setup_signs_the_uninstaller_and_setup():
    block = ISS[ISS.index("#ifdef SignSetup"):]
    block = block[:block.index("#endif")]
    assert "SignTool=voxlingsign" in block and "SignedUninstaller=yes" in block
    assert re.search(r'if \(\$SignCommand\) \{.*?"/DSignSetup", \("/Svoxlingsign="', BUILD, re.S)
    # Inno's own words for the file and for a quote: real quotes are lost on the way to it.
    assert """.Replace('"{file}"', '$f').Replace("{file}", '$f').Replace('"', '$q')""" in BUILD


def test_signatures_are_sha256_and_timestamped_by_microsoft():
    code = " ".join(_code(SIGN).split())
    assert '"sign", "/v", "/fd", "SHA256", "/tr", $TimestampUrl, "/td", "SHA256"' in code
    assert '$TimestampUrl = "http://timestamp.acs.microsoft.com"' in code


def test_the_signing_tools_are_fixed_versions_checked_by_hash():
    assert len(re.findall(r'Version = "[\d.]+"\s+Sha512 = "[A-Za-z0-9+/]{86}=="', SIGN)) == SIGN.count("Id = ") == 2
    check, unpack = SIGN.index("-cne $Package.Sha512"), SIGN.index("ExtractToDirectory(")
    assert check < unpack, "nothing is unpacked before its hash is checked"


def test_a_failed_signature_stops_the_build():
    code = _code(SIGN)
    assert "if ($LASTEXITCODE -ne 0) { $failure =" in code
    assert code.rstrip().endswith("exit 1")
    assert re.search(r"if \(\$LASTEXITCODE -ne 0\) \{ throw", BUILD), "build.ps1 stops when the command fails"
    for call in ("sign.ps1 -Prepare", "build.ps1 -Python", "verify_signatures.ps1", "smoke_test.ps1"):
        assert "continue-on-error" not in _step(call)[1]


# --------------------------------------------------------------------------- the checks before the release


def test_everything_signed_is_checked_before_anything_is_kept_or_released():
    prepare, build = _step("sign.ps1 -Prepare")[0], _step("build.ps1 -Python")[0]
    check, step = _step("verify_signatures.ps1")
    smoke, keep, release = (_step(x)[0] for x in ("smoke_test.ps1", "actions/upload-artifact@", "gh release create"))
    assert prepare < build < check < smoke < keep < release
    for name in ("Voxling/Voxling.exe", "voxling-cli.exe", "$setup)"):
        assert name in step, name
    assert "always()" not in WORKFLOW and "failure()" not in WORKFLOW, "no step runs after a failed one"


def test_the_uninstaller_is_checked_once_installed():
    block = SMOKE[SMOKE.index("if ($Signed) {"):]
    block = block[:block.index("$entry =")]
    for name in ("Voxling.exe", "voxling-cli.exe", "unins000.exe"):
        assert f'"{name}"' in block
    assert "verify_signatures.ps1" in block and "Check $false" in block
    installed, removed = SMOKE.index("silent install finished"), SMOKE.index('-FilePath (Join-Path $dir "unins000.exe")')
    assert installed < SMOKE.index("if ($Signed) {") < removed


def test_a_signature_must_be_valid_its_own_and_timestamped():
    code = _code(VERIFY)
    for need in ('.Status -ne "Valid"', '.SignatureType -ne "Authenticode"', "-not $signature.TimeStamperCertificate",
                 "$publishers.Count -gt 1"):
        assert need in code, need
    assert re.search(r"if \(\$bad\.Count\) \{.*?\bthrow\b", code, re.S)
    assert '"Signed by: $($publishers[0])"' in code


def test_the_checksum_is_of_the_signed_installer():
    # Inno Setup signs while it compiles; the checksum is taken after that, and nothing signs later.
    compile_, checksum = BUILD.index("Invoke-Checked $Iscc $isccArgs"), BUILD.index("Get-FileHash $Setup")
    assert compile_ < checksum < BUILD.index('"$Setup.sha256"')
    assert "SignCommand" not in BUILD[checksum:]
    build = _step("build.ps1 -Python")[0]
    assert not any("sign.ps1" in s for s in _steps()[build + 1:])
    # And the workflow compares the two.
    assert '-Checksum "$setup.sha256"' in _step("verify_signatures.ps1")[1]


# --------------------------------------------------------------------------- secrets


def test_no_secret_is_printed():
    for step in _steps():
        run = step[step.index("run:"):] if "run:" in step else ""
        assert "secrets." not in run, "a secret goes in through env, never into a command line"
    secret = r"AZURE_\w+|ACTIONS_ID_TOKEN\w*|Get-IdentityToken|\$answer|\$Token\b|\$tokenFile"
    for line in _code(SIGN).splitlines():
        said = re.search(r"(Write-(Host|Output|Verbose|Warning|Error)|\bthrow\b).*", line)
        if said:
            shown = said.group().replace("$(Get-Subject (Get-IdentityToken))", "")  # one public claim: who the job is
            assert not re.search(secret, shown), line.strip()
    assert ").sub\n" in SIGN[SIGN.index("function Get-Subject"):SIGN.index("function Install-Package")]
    assert "/debug" not in _code(SIGN) and "Set-PSDebug" not in SIGN
    assert "Remove-Item -Force $tokenFile" in SIGN[SIGN.rindex("finally"):], "the token file never outlives a signature"
    # The settings handed to later steps through GITHUB_ENV carry no id.
    handed = next(x for x in SIGN.splitlines() if "$env:GITHUB_ENV" in x)
    assert "AZURE" not in handed and "oken" not in handed


@pytest.mark.parametrize("path", [".github/workflows/release.yml", "packaging/sign.ps1", "packaging/verify_signatures.ps1",
                                  "packaging/build.ps1", "packaging/voxling.iss", "docs/code-signing.md"])
def test_no_azure_id_is_in_the_repository(path):
    guids = re.findall(r"(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", _read(*path.split("/")))
    assert [g for g in guids if g.upper() != "5BF65AFF-2721-4C91-B5CE-6EF35D2FCFC8"] == [], "only Setup's own AppId"


# --------------------------------------------------------------------------- the page for the owner


def test_the_page_names_every_setting_the_workflow_reads():
    read = set(re.findall(r"\b(?:secrets|vars)\.(\w+)", WORKFLOW))
    assert read == {*SECRETS, *VARIABLES, "SIGNING_ENABLED"}
    for name in read:
        assert f"`{name}`" in DOC, name
    names = re.search(r"\$names = @\(([^)]*)\)", SIGN).group(1)
    assert set(re.findall(r'"(\w+)"', names)) == {*SECRETS, *VARIABLES}
    assert "Artifact Signing Certificate Profile Signer" in DOC and "Public Trust" in DOC
    # The environment in the workflow, in the credential's subject and on the page is one and the same.
    assert ":environment:release" in DOC
    assert "### When the first signed build fails" in DOC and "When the first signed build fails" in SIGN
