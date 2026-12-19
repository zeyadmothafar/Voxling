# Signing the Windows download

Voxling's installer is not signed yet. Until it is, Microsoft Defender
SmartScreen shows **"Windows protected your PC"** when someone opens
`Voxling-Setup-<version>.exe`, and they have to choose **More info > Run anyway**.
Many people stop there. Signing is the single biggest thing left between the
build and a smooth download for non-technical users.

Nothing has been bought or signed. This page is what a maintainer needs to
decide and set up. Prices are typical list prices at the time of writing:
check the vendor's page before you buy.

## What signing does, and does not do

- A signature proves who made the file and that nobody changed it since.
  Windows then shows the publisher's name instead of "Unknown publisher".
- **SmartScreen reputation is separate.** It builds up as many people download
  and run files signed with the same certificate without problems. A brand-new
  certificate, of any kind, can still see the warning for the first days or weeks
  of downloads. Since 2024, EV certificates no longer skip this: Microsoft treats
  them like the others for SmartScreen.
- Since June 2023 every publicly trusted code-signing certificate (OV and EV)
  must keep its private key in hardware: a USB token, or a cloud signing service
  (HSM). You can no longer just download a `.pfx` file. On GitHub Actions that
  means a cloud signing service, because there is no USB port.

## The options

| Option | Who can get it | Cost (about) | Works on GitHub Actions | Notes |
|---|---|---|---|---|
| **Azure Trusted Signing** (Microsoft) | Organisations in many countries, individuals in some; identity checked by Microsoft | ~US$10 a month | Yes, with `signtool` and Microsoft's dlib | Microsoft's own service; certificates renew themselves. Usually the simplest and cheapest if you qualify. |
| **SignPath Foundation** | Open-source projects that qualify | Free | Yes (their GitHub integration) | Signed as "SignPath Foundation" for the project, not in your own name. Has review requirements. |
| **OV certificate** (Sectigo, DigiCert, SSL.com, Certum and others) | Organisations, and in some cases individuals | ~US$200 to 500 a year, plus a token or cloud signing fee | With the vendor's cloud signing (for example SSL.com eSigner, DigiCert KeyLocker) | Shows your name. Reputation builds with downloads. |
| **EV certificate** | Registered organisations only | ~US$300 to 700 a year, plus token or cloud | With cloud signing | Stricter identity check. No longer skips SmartScreen's reputation, so OV is usually enough for an app. |
| **Certum open-source certificate** | Individual open-source developers | ~€30 to 70 a year, plus a card or SimplySign cloud | With SimplySign, awkwardly | Shows "Open Source Developer, <name>". Cheapest certificate in your own name. |

**Suggestion:** apply for Azure Trusted Signing first. If Voxling does not qualify,
use SignPath Foundation while Voxling is free and open source, or an OV
certificate with cloud signing once there is a company behind the paid tier.

## Plugging it into the build

`packaging/build.ps1` signs when the environment variable `VOXLING_SIGN_COMMAND`
is set. It is a command line with `{file}` where the file to sign goes. The
script signs `Voxling.exe` and `voxling-cli.exe` before packing them, then hands the
same command to Inno Setup, which signs `Voxling-Setup-<version>.exe` and the
uninstaller inside it (`SignTool=voxlingsign` in `voxling.iss`).

With a certificate in the Windows certificate store (a USB token, or a cloud
service whose driver puts it there):

```powershell
$env:VOXLING_SIGN_COMMAND = 'signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a "{file}"'
```

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

With Azure Trusted Signing (after installing the Windows SDK's `signtool` and the
Trusted Signing client, and writing `metadata.json` with your account and
certificate profile):

```powershell
$env:VOXLING_SIGN_COMMAND = 'signtool sign /v /fd SHA256 /tr http://timestamp.acs.microsoft.com /td SHA256 /dlib "C:\TrustedSigning\Azure.CodeSigning.Dlib.dll" /dmdf "C:\TrustedSigning\metadata.json" "{file}"'
```

Always timestamp (`/tr`): a timestamped signature stays valid after the
certificate expires.

On GitHub Actions, store the command as the repository secret
`VOXLING_SIGN_COMMAND` (Settings > Secrets and variables > Actions). The release
workflow passes it to `build.ps1`. A secret saved under the old name,
`VAYKE_SIGN_COMMAND`, still works (Voxling was called Vayke up to 0.4.0). Cloud services also need their own login
step before the build (for Azure, `azure/login` with a federated credential);
add it to `.github/workflows/release.yml` when the account exists.

Check a signed file:

```powershell
Get-AuthenticodeSignature dist\Voxling-Setup-0.5.0.exe | Format-List Status, SignerCertificate
```

## Until then

- Publish the SHA-256 of every installer next to it (`build.ps1` writes
  `Voxling-Setup-<version>.exe.sha256`) so careful users can check the download.
- Submit each new installer to Microsoft as a false positive if Defender
  flags it: <https://www.microsoft.com/wdsi/filesubmission>.
- The README tells users what the SmartScreen warning looks like and how to get
  past it.
