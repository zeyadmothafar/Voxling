# Signing the Windows download

Voxling's installer is **not signed yet**. The build is ready to sign, using
Microsoft's **Azure Artifact Signing** (formerly Trusted Signing).
Signing stays off until the steps on this page are done. Until then every build
works as before, unsigned.

## What signing changes for users

- Windows shows the company's name as the publisher instead of
  **"Unknown publisher"**, and can tell if anyone changed the file.
- The blue **"Windows protected your PC"** warning does **not** disappear at once.
  Windows drops it once enough people have downloaded the file, and each new
  version starts again. A signature helps people trust the file, but it does not
  switch the warning off.
- The company's legal name, city and country become public. They are inside every
  signed file, and in the build's log on GitHub.

What gets signed: `Voxling.exe`, `voxling-cli.exe`, the installer, and the
uninstaller inside it. Libraries made by others (Python, Qt and so on) are left
as their makers shipped them: our signature would claim we made them.

## Steps left, once Microsoft approves the company

Microsoft says validation takes from 1 to 30 business days. In the
[Azure portal](https://portal.azure.com), open the signing account
(`voxling-signing`) > **Identity validations**. When it says **Completed**, do
these in order. It takes about half an hour, once.

### 1. Create the certificate profile (Azure)

1. In the signing account, open **Certificate profiles** > **Create** >
   **Public Trust**.
2. Name it `voxling-public`.
3. Under **Verified CN and O**, choose the approved company.
4. Leave the street address and postal code unticked, or they become public too.
5. Choose **Create**.

### 2. Create the identity GitHub signs in as (Azure)

1. Search for **App registrations** at the top of the portal > **New registration**.
2. Name it `voxling-github-signing`, leave everything else as it is, and choose
   **Register**.
3. Keep this page open. You need its **Application (client) ID** and
   **Directory (tenant) ID** in step 5.

### 3. Tell Azure to trust this repository (Azure)

There is no password to create. GitHub proves which job is running, and Azure
accepts only the job described here.

1. In the app registration: **Certificates & secrets** > **Federated credentials** >
   **Add credential**.
2. For the scenario, choose **Other issuer**. Don't use the GitHub one: it can fill
   in an older form of the subject, which does not match this repository.
3. Fill in exactly:

| Field | Value |
|---|---|
| Issuer | `https://token.actions.githubusercontent.com` |
| Type (if asked) | Explicit subject identifier |
| Subject identifier (Value) | `repo:zeyadmothafar@241987534/Voxling@1498758316:environment:release` |
| Name | `voxling-release` |
| Audience | `api://AzureADTokenExchange` |

The two numbers are GitHub's public ids for the account and the repository. The
last part, `release`, is the GitHub environment made in step 5. Azure can't match a
pattern such as "every version tag" here, so the environment does that job.

### 4. Allow it to sign (Azure)

1. Open the signing account > **Access control (IAM)** > **Add** >
   **Add role assignment**.
2. Choose the role **Artifact Signing Certificate Profile Signer** > **Next**.
3. **User, group, or service principal** > **Select members**. Search for
   `voxling-github-signing` by name (it is not listed until you search) and select it.
4. **Review + assign**. It can take a few minutes to work.

This allows it to sign with any profile in the account, and there is only one.

### 5. Add the settings (GitHub)

Open the repository's
[Settings](https://github.com/zeyadmothafar/Voxling/settings).

**The environment.** **Environments** > **New environment** > name it `release`.
Under **Deployment branches and tags**, choose **Selected branches and tags** and
add two rules: branch `main` and tag `v*`. Nothing else can then sign.

**The secrets.** **Secrets and variables** > **Actions** > tab **Secrets** >
**New repository secret**:

| Secret | What to paste |
|---|---|
| `AZURE_TENANT_ID` | Directory (tenant) ID, from step 2 |
| `AZURE_CLIENT_ID` | Application (client) ID, from step 2 |

**The variables.** Same page, tab **Variables** > **New repository variable**:

| Variable | Value |
|---|---|
| `SIGNING_ENDPOINT` | `https://eus.codesigning.azure.net/` (East US, the account's region) |
| `SIGNING_ACCOUNT` | `voxling-signing` |
| `SIGNING_PROFILE` | `voxling-public` |
| `SIGNING_ENABLED` | `true` (add this one last: it switches signing on) |

Paste these values only on GitHub. Never put the two ids in a file, an issue or a
message.

### 6. Try it before a release

1. Open **Actions** > **Windows installer** > **Run workflow**, on `main`. This
   builds and signs everything but makes no release.
2. When it is green, the run's page shows **Signed by:** and the company's name.
3. Download **Voxling-Setup** from the same page, right-click the `.exe` >
   **Properties** > **Digital Signatures**. The company's name should be there.

The next version tag then makes a signed draft release. After it is published,
the README's sentence "The installer is not signed yet" should go.

### When the first signed build fails

Nothing is released when signing fails. Open the red step in the run:

| What it says | What to do |
|---|---|
| "these are not set in the repository's Actions settings" | Add the names it lists (step 5) |
| "not allowed to deploy to release" | Add the branch or tag to the environment's rules (step 5) |
| `AADSTS700213` or "No matching federated identity record" | Under **Get ready to sign**, find "This job signs in to Azure as:". The credential's subject (step 3) must be exactly that text |
| `AADSTS700016` | `AZURE_CLIENT_ID` or `AZURE_TENANT_ID` is wrong |
| `403` or "Forbidden" | The role is missing or minutes old (step 4), or the account, profile or endpoint name is wrong |
| "its SHA-512 differs" | Microsoft's signing tool is not the expected file. Don't work around it: ask a developer |

## Switching signing off

Change the variable `SIGNING_ENABLED` to `false`, or delete it. The next build is
unsigned, as today. Everything else can stay. To cut off access at once, delete
the federated credential from step 3.

## Cost

About **US$9.99 a month** for the Basic plan, with 5,000 signatures a month
included. One release uses about four. Azure charges from the day the account was
created, whether or not anything is signed, and the bill stops only when the
account is deleted. Prices change:
[check Microsoft's page](https://azure.microsoft.com/en-us/pricing/details/artifact-signing/).

## Every year

- **Renew the company's validation.** It has an end date, shown in the portal under
  **Identity validations**. Put it in a calendar: Microsoft starts sending
  reminders 60 days before. To renew, create a new validation, then choose it in the
  certificate profile. If it runs out, signing stops, and so do release builds.
- Releases that are already signed stay valid. Each signature carries Microsoft's
  timestamp, so it outlives the certificate, which lasts only three days and is
  renewed by Microsoft.
- Don't delete the certificate profile and make a new one without a reason. Windows
  can treat the new one as a different signer.

## Mac

This page is about Windows only. The Mac preview needs Apple's own signing, through
the paid Apple Developer Program. That is a separate step and is not set up.

## For developers

- `.github/workflows/release.yml` decides whether to sign (`SIGN`). It signs only when
  `SIGNING_ENABLED` is `true`, on a version tag or a manual run. No pull request
  starts that workflow.
- `packaging/sign.ps1 -Prepare` fetches Microsoft's `signtool` and signing client
  (fixed versions, checked by SHA-512) and sets `VOXLING_SIGN_COMMAND`. `build.ps1`
  runs that command on the two programs, then hands it to Inno Setup (`SignTool=` in
  `voxling.iss`), which signs the uninstaller while compiling, and then Setup.
- The job signs in with OpenID Connect. GitHub's identity token lasts about five
  minutes, so `sign.ps1` asks for a new one for every file. `azure/login` once at the
  start would run out before Setup is ready, and Microsoft's
  `azure/artifact-signing-action` can't sign the uninstaller inside Inno Setup.
- `packaging/verify_signatures.ps1` checks the programs, Setup and its `.sha256`.
  `smoke_test.ps1 -Signed` checks the installed programs and the uninstaller.
- To sign on your own PC with another certificate, set `VOXLING_SIGN_COMMAND`
  yourself, with `{file}` where the file goes:

```powershell
$env:VOXLING_SIGN_COMMAND = 'signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a "{file}"'
```
