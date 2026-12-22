# Voxling for Mac

**Developer preview for Apple Silicon, macOS 14 or newer.** This preview shares the Voxling 0.5.4 codebase with Windows. It uses its own entry point and UI and shares Voxling's model providers, audio streams, image requests, connection manager, spending ledger and redaction. See [NOTICE](../NOTICE) for existing credits. Interactive permission checks, live services and distribution signing require a Mac and test accounts.

**What has been proved so far.** The offline tests run with stand-ins for macOS, the providers and the apps. Nobody has yet used this version on a real Mac. The [checklist](#native-acceptance-checklist) says what still has to be tried by hand.

## What works, what differs, what is missing

| Windows ability | On the Mac | Notes |
|---|---|---|
| Typed questions, a photo, the camera, one window, the main display | Works | One request at a time. No conversation history is attached. |
| Voice conversation (Gemini Live, OpenAI Realtime) | Works differently | You can talk, interrupt and share the display. The voice guide only explains: it has no tools and does nothing by itself. A command you say is offered for review. A plain "yes" right after that offer ends the voice and opens the review, and the review still asks before anything runs. |
| Echo cancellation | Works differently | The Windows echo canceller is not available. The Mac uses the simpler echo rules. Headphones give the best result. |
| Opening apps and folders, new empty documents | Works | Each needs a yes. "Open" means Voxling saw the app running. When it cannot check, it says so. |
| Jobs of several steps | Works differently | Chain commands with "then", or choose **Plan a job** and let the planning model write the steps. A step can only be one of the commands listed below. You approve each step before it runs, and the job stops at the first no or failure. It cannot write, send, edit or read content. |
| "Done" only after a check | Works | A job is called done only when every step was checked. Otherwise the window says **Check the app**. |
| Only a plain yes counts as a yes | Works | The same rules as on Windows, in five languages. |
| Calendar events | Works differently | Voxling prepares a draft with the exact day and time. You save it yourself, and Voxling never says it is in your calendar. The command around the title and time is in English. |
| News stories and search results in new tabs | Works differently | Safari only, from the front page, read through Accessibility. You see every address before the tabs open. |
| Web pages to Word | Works differently | Safari only, and only pages that are already open. |
| Office documents | Works differently | Reads Word, Excel and PowerPoint files and saves a new Word copy that you edit yourself. It does not control Word, Excel or PowerPoint, and there is no AI rewrite. |
| Clicking and typing in other apps | Works differently | One reviewed click on a named button, or one navigation key, at a time. No typing. |
| Finding something on the screen | Works | Main display only. |
| Creating images | Works | Preview first, then save as PNG. |
| App connections (Todoist, Notion, Jira and Confluence, Linear, GitHub) | Works differently | Reading only, one reviewed request at a time. No custom servers. |
| Both kinds of Google key, free and paid keys explained | Works | Kept in macOS Keychain. |
| Damaged settings file restored from its copy | Works | Voxling says so when it starts. |
| Daily and monthly spending limits | Works | Saved between starts. |
| Interface in English, Arabic, Spanish, French and Dutch | Works | The same catalogues as Windows. Commands are recognized in fewer forms than on Windows. |
| Floating orb, captions, global shortcuts | Works differently | Off until you turn them on, and off again after you quit. |
| Installing programs, terminal commands, file search and file changes | Not on Mac | |
| Email, Teams and WhatsApp messages | Not on Mac | |
| Charts, tables and edits inside Office | Not on Mac | |
| Workflows, personal memory, history, receipts and undo | Not on Mac | Short preferences can be kept in Keychain and added to one question. |
| Private mode, blocked apps, Allow everything | Not on Mac | Every action needs its own yes. |
| Claude, Grok and other providers | Not on Mac | Gemini and OpenAI only. |
| Automatic updates | Not on Mac | |

## Run from source

From this checkout on an Apple Silicon Mac with arm64 Python 3.11, run the following.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m voxling --doctor
python -m voxling --smoke-test
python -m pytest -p no:cacheprovider tests/test_mac_*.py
python -m voxling
```

The MCP SDK is included by default. The doctor checks imports offline. The smoke test opens the interface offscreen without prompting for device access. Use the [packaged app](../packaging/macos/README.md) for permission testing because source launches can associate access with Terminal or Python.

## First five minutes

1. Choose **Practice** and type `new Excel workbook`. The preview explains what would happen without opening Excel, looking up a key or sending a request.
2. Choose **Assistant** and try `Open Notes`. Review the request, decline it once, then approve it. Try `افتح الحاسبة`, `Ouvre Notes`, `Abre Descargas` or `Open Rekenmachine`. For unrecognized text the button names the cloud provider. Check the button before submitting anything private.
3. Open an ordinary Mac app with a visible button. Move Voxling away from that button. Choose **Find on screen** and type its label. A ring highlights a local Accessibility or Apple Vision match on the main display. The pointer never clicks in this mode.
4. Try **Control** on a harmless button. Check the target app, process and label. A click requires approval and a second matching Accessibility search. Ambiguous, changed, occluded and OCR-only matches cannot authorize clicks. Navigation commands include `page down`, `page up`, `back`, `forward`, `next field`, `previous field`, `escape`, `home` and `end`. Each approval covers one gesture. Voxling checks app identity and focus. The destination app determines the actual effect.
5. Return to **Assistant**. Select Gemini or OpenAI, then choose **API key** to save or remove that provider's key in macOS Keychain. The selection also determines which provider handles live voice and image creation. The interface, the example commands and the replies support English, Arabic, French, Spanish and Dutch, and your choice is kept. Arabic switches the layout to right-to-left. macOS writes its own permission prompts in the language of the Mac.

### What runs locally

Use `open` with Calculator, Notes, Finder, Safari, Mail, Calendar, Reminders, Pages, Numbers, Keynote, Microsoft Word, Excel, PowerPoint, Outlook, Downloads or Documents. Registered apps must be installed. Local creation supports `new Word document`, `new Excel workbook`, `new PowerPoint presentation`, `new Pages document`, `new Numbers spreadsheet`, `new Keynote presentation` and `new note`.

Creation uses fixed Apple Events scripts. The destination app may activate or display a template picker. Voxling does not choose a file destination or send mail. Notes creates a draft in the local account named **On My Mac**. The command may fail if the account is disabled or named differently. After a timeout, inspect the destination before retrying. An already dispatched action cannot be recalled by Stop.

### Jobs of several steps

Type a chain such as `open Notes then new Word document then open https://example.com`. It needs no key and nothing leaves the Mac. If one part is unknown, nothing runs.

For a job in your own words choose **Plan a job**. The words go to the planning model of the selected provider, and nothing else does. It answers with up to eight steps. Voxling accepts a step only when it is one of the commands above, a Safari tab or a calendar draft, and only opens addresses that you wrote. Every step then waits for your yes. Choose No or press Stop to end the job. The window shows which steps ran.

### Calendar drafts

Type `schedule an event tomorrow at 4pm called Review`. Add `in Google Calendar`, `in Outlook.com`, `in Outlook on the web` or `in Teams` for another calendar. The review shows the exact day and time. It says so when you did not mention morning or afternoon and when Voxling worked the day out from your words. If the day or time is unclear, Voxling asks and does nothing. For Apple Calendar it makes an `.ics` file to import. For the others it opens a form you save yourself. Add guests, places and repeats in the draft.

### Stories and search results

With a news page or a search results page in front in Safari, type `open the top 3 news stories` or `open 5 search results`. Voxling reads the links through Accessibility, shows their titles and addresses, and opens them after your yes.

### Office documents

Choose **Documents** to read a Word, Excel or PowerPoint file on this Mac. For a Word file you can edit the text and export it as a new Word copy. The original is never changed and an existing file is never replaced. The copy holds plain paragraphs, without the original's layout. Nothing is sent to an AI service.

### Safari tabs

Type `open five new blank tabs in Safari` or `open https://example.com https://example.org`. Review the destinations before approving. Each request can open up to 20 tabs. After a partial result, type `continue opening tabs` to review only destinations that have not been attempted. Check Safari yourself if a result is uncertain. Opening URLs contacts those sites.

### Safari to Word

Open up to ten pages in one Safari window. Select **Safari to Word**, paste their exact HTTPS addresses separated by spaces, choose a folder and review the list. Addresses with query strings or fragments are rejected. Only a single matching tab in the front Safari window qualifies for each address. Voxling reads the displayed text with Safari Automation. It never asks an AI service to summarize the page. Each new DOCX contains a title, source URL and up to 48,000 characters. Existing names are skipped. Stop prevents subsequent saves once the current operation finishes. Check the chosen folder for partial results. A cloud-synced folder may upload those documents.

### What leaves the Mac

| Choice | What happens |
|---|---|
| Typed question | The selected provider receives the question. No automatic conversation history is attached. Settings can save short preferences to Keychain. Load or type preferences and check **Include once** for one typed request. |
| Main display | One screenshot accompanies a typed request. A live conversation can send changing frames up to once per second. Capture excludes Voxling or fails. Sharing resets after the request. Close sensitive content first. |
| One window | Select a visible window for an isolated snapshot. Inspect the preview before asking. If the selected window changes or disappears during selection, choose it again. There is no whole-screen fallback. |
| Photo or camera | One re-encoded image accompanies a typed question. The camera runs during local preview. The camera, file and single-window options use one attachment slot and disable voice and full-display sharing while attached. |
| Plan a job | The selected provider receives the words of the job. |
| Voice | The selected provider receives live audio including spoken commands. A final recognized command offers to end voice for separate review. Model replies cannot issue commands. The preview ends after 60 quiet seconds, 10 minutes total or an estimated USD 1 of reported usage. |
| Create image | Select an aspect ratio and review the request. After approval the selected provider receives the prompt. Preview the image in memory. Choose **Save PNG** to write it to a path you select. Cancelling an already submitted request may still incur a charge. |
| Apps | Manually connect to Todoist, Notion, Jira and Confluence, Linear or GitHub. The first four use browser sign-in. GitHub uses a personal access token. The app stores sign-in details in Keychain. Choose a tool marked read-only that also passes Voxling's policy and review its JSON arguments. They go to that service. Results are displayed as text and never forwarded automatically to a model. Use **Sign out** to forget the connection. |

Settings shows estimated AI spending today and this month. Daily and monthly limits are saved. If a configured limit is reached or cannot be checked, new paid requests are blocked. Late reports and active calls can exceed limits. Provider invoices are authoritative. The shared ledger stores model names, timestamps, token counts when available and estimated amounts under `~/Library/Application Support/Voxling/data/spending`. The Mac UI keeps transcripts and screen images in memory. A provider may retain data according to its own terms.

### Permissions and stopping

- **Microphone** and **Camera** are requested when those features are used.
- **Screen Recording** enables screenshots, single-window snapshots and OCR. **Accessibility** enables UI inspection and reviewed input. You can request these in Settings. Reopen Voxling after changing access if macOS requires it.
- **Automation** is per application for document creation and Safari tabs. Denial should give an actionable error.
- **Input Monitoring** is used only if global shortcuts are enabled. Control + Option + Space starts voice. Press Esc twice to stop. The passive listener does not suppress input to other apps. Disable it in Settings or quit Voxling.
- In the window, use Stop or Esc. A blocked native dialog or image request may take time to return even when the result has been discarded. The optional floating orb, menu bar and live captions provide additional controls. Orb and shortcut settings reset when Voxling quits.

## Native acceptance checklist

Record the OS version, hardware, permission state and outcome for each check. Use a test account and disposable content. The offline tests exercise fakes and cannot certify these interactions.

| Area | Required observation |
|---|---|
| Packaging | On a clean arm64 profile, build and mount the DMG, verify its checksum, launch the app and confirm no first-launch device prompts. |
| Keychain and billing | Save, replace, relaunch and remove test keys. Deny Keychain access. Verify there is no plaintext fallback. Check the cost record and both limits. |
| Capture | Deny access, then allow it. Check Retina scaling, a secondary display, an occluded window and a closed target. Verify Voxling and unrelated windows stay out of the chosen snapshot. |
| Input | Reject and approve one benign click. Change focus, move the target or take over the mouse before dispatch. Check duplicate labels, secure fields and permission revocation. |
| Productivity | Test macOS Automation denial, a missing app, installed iWork and Office versions, and localized Notes accounts. |
| Jobs | Approve and refuse steps of a chain. Press Stop during a step. Check that "is open" matches what is on the screen, and that a missing app stops the job. |
| Calendar | Import an `.ics` draft and check its day, time and time zone. Open a draft in Google Calendar, Outlook and Teams. |
| Safari links | Read stories and search results on a few real pages. Compare the listed addresses with the page. |
| Documents | Open the exported copy in Word and in Pages. |
| Languages | In all five languages look for cut-off text, Yes and No in the dialogs, and the right-to-left layout in Arabic. |
| Voice and camera | Talk, interrupt and let it answer, with the speakers and with headphones. Say a command and then "yes". Exercise denial, device disconnect, interruption during playback, network loss, double Esc, Stop and Cmd+Q. Verify microphone and camera indicators turn off. |
| Providers and services | Test each provider with a disposable question, review the exact attachment, then test MCP refusal, reconnect, sign-out and read-only restrictions. |
| Distribution | Verify Developer ID signature, notarization acceptance and stapling before external beta distribution. Keep signing material out of the repository. |

## Remaining gaps

The table at the top lists what the Mac does not have. A successful simulated test run does not establish that a feature works on a real Mac.

The [macOS workflow](../.github/workflows/macos.yml) runs on a Mac when triggered in GitHub. It builds and checks the disk image and keeps it and its SHA-256 checksum for seven days. It does not publish a release. The development DMG uses ad-hoc signing. [Build instructions](../packaging/macos/README.md) also cover optional local signing and notarization.
