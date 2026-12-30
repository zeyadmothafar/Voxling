# Voxling for Mac

**Developer preview for macOS 14 or newer, on Apple Silicon and Intel Macs.** This preview is Mac preview 4 and shares the Voxling 0.6.8 codebase with Windows. It uses its own entry point and UI and shares Voxling's model providers, audio streams, image requests, connection manager, spending ledger and redaction. See [NOTICE](../NOTICE) for existing credits. Interactive permission checks, live services and distribution signing require a Mac and test accounts.

**What has been proved so far.** Voxling's whole test suite runs on GitHub's Macs, Apple Silicon and Intel, and tests that only Windows can run are skipped there with their reason. The Mac parts are tested with stand-ins for the microphone, the screen, the providers and the apps. The built app is started from its disk image, offline and without a display, on macOS 15 and macOS 26. It also knocks at Voxling's real voice service with a made-up key, without the certificates a build machine has, and must be told that the key is unknown. One person has tried the first two previews on a real Mac ([what they found](#tests-on-a-real-mac)). Previews 3 and 4 have not been tried on one yet. The [checklist](#native-acceptance-checklist) says what still has to be tried by hand.

**Pictures of the screen cover passwords.** Voxling paints over password fields, password managers and banking apps before a picture of the main display or of a window goes anywhere, as on Windows. [What is covered and what is not](#what-is-covered-in-pictures-of-the-screen) has the details. GitHub's Macs check it with real windows and made-up passwords in Safari, Chrome and Edge. Nobody has used it in daily work yet, so still close sensitive content before you share the screen.

## What works, what differs, what is missing

| Windows ability | On the Mac | Notes |
|---|---|---|
| Typed questions, a photo, the camera, one window, the main display | Works | One request at a time. The assistant remembers what you typed and its answers until **Clear conversation**, and it acts with the same tools as voice. |
| Voice conversation (Gemini Live, OpenAI Realtime) | Works differently | You can talk, interrupt and share the display, and ask in your own words for [what the assistant can do](#what-the-assistant-can-do). It opens apps, folders and empty documents at once. Before anything else it asks, aloud and in the window, and a spoken "yes" or the button counts. The conversation goes on either way. |
| A permission question said aloud by Voxling itself | Not on Mac | In a conversation the assistant asks aloud. Outside one the question is only shown, and only its Yes button allows anything. |
| A cough, a sneeze or a laugh does not end an answer | Works | The same judge of sounds as on Windows. The voice pauses, and goes on when there were no words. |
| Answers only in your language | Works | An answer that comes in another language is not played. Voxling asks for it again, starts the conversation again with the language fixed, and tells you if that fails too. |
| Captions that follow the voice | Works | The words appear as they are spoken, in the window and beside the orb. |
| Echo cancellation | Works differently | The Windows echo canceller is not available. The Mac uses the simpler echo rules, and leaves out a line that only repeats what Voxling is saying. Headphones give the best result. |
| Opening apps and folders, new empty documents | Works | Without a question. A new note asks first, because Notes saves it. "Open" means Voxling saw the app running. When it cannot check, it says so. |
| Jobs of several steps | Works differently | Ask the assistant for several things together and answer one question for all of them, chain commands with "then", or choose **Plan a job** and let the planning model write the steps. A step can only be one of the commands listed below. In a typed chain and in **Plan a job** you approve each step before it runs. The job stops at the first no or failure. It cannot send, edit or read content. |
| "Done" only after a check | Works | A job is called done only when every step was checked. Otherwise the window says **Check the app**. |
| Only a plain yes counts as a yes | Works differently | The same words as on Windows, in five languages. On the Mac a spoken yes counts only after the voice has asked the question to its end. The button always counts. |
| Calendar events | Works differently | Voxling prepares a draft with the exact day and time. You save it yourself, and Voxling never says it is in your calendar. Ask the assistant in any of the five languages; the typed command that works without a key is in English. Changing, checking or deleting events that exist is not on the Mac. |
| Guests by name | Works differently | From your people list (Settings > **Your people**) or an address you give. A person is found by the name you say, in Arabic or Latin letters and in any usual spelling: سارة, Sara and Sarah are one name. Two people who fit are both named and you choose; a name that is only alike is offered, never taken; people who are not in the list are asked about by name, all at once. An address is never guessed. The review shows every address, and only its Yes button goes on. Voxling puts the guests in a Google Calendar, Outlook or Teams draft and you save or send it. It does not look names up in the calendar's own suggestions, and Apple Calendar drafts take no guests: the review lists the names as you said them, for you to add. |
| Email drafts | Works differently | Opens a draft in your mail app, Gmail or Outlook on the web with the people you named, found in your people list in the same way as guests. The assistant can write the subject and the text; you see every word before the draft opens. You press Send. It does not read, change or translate emails, and attaches nothing. |
| News stories and search results in new tabs | Works differently | Safari only, from the front page, read through Accessibility. You see every address before the tabs open. |
| A video on YouTube | Works differently | Ask for the latest video about something, or simply for one. Voxling reads YouTube's own search data, where adverts, shorts, channels and playlists are marked, picks a real video and asks with its title and date. After your yes it opens the video's own page in Safari. "Latest" goes by the date YouTube gives; when it gives none, Voxling says that there may be a newer one. It does not summarize videos, pick from a page that is already open, or open the third or fourth result. |
| "Always allow" for some steps | Not on Mac | The steps it covers on Windows, making images and summarizing videos, are not steps of the Mac's assistant. |
| Summaries of news and web pages in Word | Works differently | Up to 10 pages: the stories of the page in front in Safari, that page itself, or addresses you give. After one yes, the provider you chose summarizes them and Voxling writes the Word files itself, one for all or one for each. Pages behind a sign-in are not read. |
| Web pages to Word | Works differently | Safari only, and only pages that are already open, by the exact address you give. No other tab's text is read. |
| Office documents | Works differently | Reads Word, Excel and PowerPoint files and saves a new Word copy that you edit yourself. It does not control Word, Excel or PowerPoint, and there is no AI rewrite. |
| Clicking and typing in other apps | Works differently | One click on a named button, or one navigation key, at a time, each after your yes. The assistant clicks nothing that sends, pays, deletes, signs in or up, shares, installs or allows something, no button that only says OK, Yes or Continue, and no password field. No typing. |
| Finding something on the screen | Works | Main display only. |
| Password fields, password managers and banking apps painted over in pictures of the screen | Works differently | The same words and lists as on Windows. The Mac checks every window that shows, not only the one in front. A window it cannot check is covered whole, and Firefox always is. Without the Accessibility permission no picture is taken. |
| Creating images | Works | Preview first, then save as PNG. |
| App connections (Todoist, Notion, Jira and Confluence, Linear, GitHub) | Works differently | Reading only, one reviewed request at a time. No custom servers. |
| Both kinds of Google key, free and paid keys explained | Works | Kept in macOS Keychain. |
| A Voxling key: one key for everything | Works differently | Choose **Voxling** in the list of services, then **API key**. Voxling checks the key before it keeps it in Keychain, and shows the plan, how much of the month is used and, in the first days of a new plan, how much can be used for now and when the rest opens. For a cancelled plan it shows the day and time the plan ends. The key goes to Voxling's own service only, and no other key is used in its place. Keys of your own can stay saved: the list decides which one is used. |
| Damaged settings file restored from its copy | Works | Voxling says so when it starts. |
| Daily and monthly spending limits | Works | Saved between starts. They count for keys of your own. A Voxling plan has its monthly allowance instead. |
| Interface in English, Arabic, Spanish, French and Dutch | Works | The same catalogues as Windows. Commands are recognized in fewer forms than on Windows. |
| Floating orb, captions, global shortcuts | Works differently | Off until you turn them on, and off again after you quit. |
| Installing programs, terminal commands, file search and file changes | Not on Mac | |
| Reading and sending email, Teams and WhatsApp messages | Not on Mac | |
| The Windows skills (Windows UI Automation, the Teams app, Office itself, Paint, fast clicks on the screen) | Not on Mac | They are not in the Mac app and are never offered to a model there. |
| Charts, tables and edits inside Office | Not on Mac | |
| Workflows, personal memory, history, receipts and undo | Not on Mac | Short preferences can be kept in Keychain and added to one question. |
| Private mode, blocked apps, Allow everything | Not on Mac | Everything but opening asks for a yes, and nothing turns that off. |
| Claude, Grok and other providers | Not on Mac | Gemini, OpenAI and a Voxling key only. |
| Automatic updates | Not on Mac | |

## Run from source

From this checkout on a Mac with Python 3.11 made for its processor, run the following.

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

Without a saved key Voxling begins with three steps: your Voxling key or a key of your own, what macOS has to allow with the reason for each, and quitting once so that Screen Recording works. **Not now** skips the key. After that the window opens with **Start talking**, three commands to try and a line to type in. **Task** below that line switches between the tasks named here.

1. Choose **Practice** and type `new Excel workbook`. The preview explains what would happen without opening Excel, looking up a key or sending a request.
2. Choose **Assistant** and try `Open Notes`: it opens at once. Type `new note`, decline it once, then approve it. Try `افتح الحاسبة`, `Ouvre Notes`, `Abre Descargas` or `Open Rekenmachine`. The line under the field says whether a request stays on your Mac or goes to a service. Check it before you send anything private.
3. Open an ordinary Mac app with a visible button. Move Voxling away from that button. Choose **Find on screen** and type its label. A ring highlights a local Accessibility or Apple Vision match on the main display. The pointer never clicks in this mode.
4. Try **Control** on a harmless button. Check the target app, process and label. A click requires approval and a second matching Accessibility search. Ambiguous, changed, occluded and OCR-only matches cannot authorize clicks. Navigation commands include `page down`, `page up`, `back`, `forward`, `next field`, `previous field`, `escape`, `home` and `end`. Each approval covers one gesture. Voxling checks app identity and focus. The destination app determines the actual effect.
5. Return to **Assistant**. Select Gemini, OpenAI or Voxling, then choose **API key** to save or remove that service's key in macOS Keychain. The selection also determines which provider handles live voice and image creation. The interface, the example commands and the replies support English, Arabic, French, Spanish and Dutch, and your choice is kept. Arabic switches the layout to right-to-left. macOS writes its own permission prompts in the language of the Mac.

### What the assistant can do

Say or type it in your own words, in any of the five languages. Spelling slips do not matter.

| At once | After your yes |
|---|---|
| Open any app that is installed on this Mac, by its name | Create a draft note |
| Open Downloads or Documents | Open other web pages, several pages, news stories or search results |
| Create an empty Word, Excel, PowerPoint, Pages, Numbers or Keynote document | Prepare a calendar event or an email as a draft |
| Open an address you just gave, or the home page of a few well-known sites, such as YouTube or Google, by name | Summarize web pages in a Word file |
| | Find a video on YouTube, the latest or the best match, and open it |
| | Click one button or press one navigation key in the app in front |
| | Do two to eight steps in a row, with one yes for all of them |
| | Open an app that may start working as soon as it opens: a script or Automator app, an installer or uninstaller, or Migration Assistant |

The model only fills in the blanks. Voxling checks every request against the same lists as a typed command, refuses anything else, and tells the assistant what really happened. The assistant cannot say yes for you. Guests and people you write to must be ones you named yourself, or one of those Voxling just asked you about: after "Which Omar do you mean: Omar Ali, Omar Hassan?" you can say "the first one". The draft still waits for your yes, with the address in full. Any other web page is asked about first.

**When a spoken yes counts.** The question is in the window, with everything it would do. The voice then asks it. Your "yes" counts only when you begin to say it after the voice has finished asking, and only for that question. What you said earlier, over the voice, or in the first moment after it does not count, nor does a "yes" whose beginning Voxling did not hear, or one that comes after you or Voxling talked about something else. Then nothing runs and Voxling asks once more. A "no" counts at any time. The Yes button always works. After two minutes without an answer Voxling takes the question back.

One limit remains: Voxling knows that the voice asked a question after the window showed it, but it cannot prove that the voice described it well. The window is what counts: it shows exactly what your yes would do. Look at it before you agree to anything that matters.

An app counts as installed when it is in Applications, in the system's Applications folder, in the Applications folder of your home, or one folder deeper, such as Utilities. The name is only compared with the apps found there: a path, an address or a command is refused. Only the app itself is opened: no document, address or command goes along with it, and nothing is typed into it. So Terminal, Script Editor or Disk Utility open at once like any other app. Voxling asks first about an app that is a script or an Automator workflow, has "install", "uninstall" or "remove" in its name, or is Migration Assistant. Other apps can also do something when they open, such as connect or play, and Voxling cannot see that beforehand. When two apps fit, or the name is only close to one, the assistant asks which you mean.

Opening is all it does with an app. It cannot type into apps, sign in anywhere, send, play media, change settings, manage files or search the web, except for a video on YouTube. It says so in one sentence.

### What runs locally

These typed commands work without a key.

Use `open` with the name of an installed app, such as `Open Notes`, `Open TV` or `Open Spotify`, or with Downloads or Documents. Local creation supports `new Word document`, `new Excel workbook`, `new PowerPoint presentation`, `new Pages document`, `new Numbers spreadsheet`, `new Keynote presentation` and `new note`.

Creation uses fixed Apple Events scripts. The destination app may activate or display a template picker. Voxling does not choose a file destination or send mail. Notes creates a draft in the local account named **On My Mac**. The command may fail if the account is disabled or named differently. After a timeout, inspect the destination before retrying. An already dispatched action cannot be recalled by Stop.

### Jobs of several steps

Type a chain such as `open Notes then new Word document then open https://example.com`. It needs no key and nothing leaves the Mac. If one part is unknown, nothing runs.

For a job in your own words ask the assistant, or choose **Plan a job** to approve every step by itself. With **Plan a job** the words go to the planning model of the selected provider, and nothing else does. It answers with up to eight steps. Voxling accepts a step only when it is one of the commands above, a Safari tab or a calendar draft, and only opens addresses that you wrote. Every step then waits for your yes. Choose No or press Stop to end the job. The window shows which steps ran.

### Calendar drafts

Type `schedule an event tomorrow at 4pm called Review`. Add `in Google Calendar`, `in Outlook.com`, `in Outlook on the web` or `in Teams` for another calendar. The review shows the exact day and time. It says so when you did not mention morning or afternoon and when Voxling worked the day out from your words. If the day or time is unclear, Voxling asks and does nothing. The calendar and the time may also come after the title: `schedule an event called Review tomorrow at 4pm in Google Calendar`. Put a title that ends in a time or a calendar in quotation marks. Without a calendar's name it is Apple Calendar: after your yes Voxling makes an `.ics` file and shows it in Finder. The event is in your calendar only when you open that file and add it. For the others it opens a form you save yourself. Add places and repeats in the draft.

Guests: `schedule a meeting with Sara and omar@example.com tomorrow at 4pm in Google Calendar called Review`, or `... called Review and invite Sara`. Add the people you invite under Settings > **Your people**. A nickname or another spelling is only needed when Voxling asks about somebody you have saved. The list is kept on this Mac only.

### Email drafts

Type `email Sara about lunch saying see you at noon`, and add `in Gmail` or `in Outlook on the web` if you want it there. Without that it opens in your mail app. The review shows who it goes to and every word. Voxling never sends it.

### Summaries in Word

With a news page in front in Safari, type `summarize the top 3 news stories into Word`, or `into separate Word files` for one file each. `summarize this page in Word` and `summarize https://example.com https://example.org into Word` work too. Choose a folder and check the list of addresses. Voxling fetches those pages itself, without your sign-ins, and sends their text to the provider shown. No file is ever written over. A page that could not be read is named in the result.

### Stories and search results

With a news page or a search results page in front in Safari, type `open the top 3 news stories` or `open 5 search results`. Voxling reads the links through Accessibility, shows their titles and addresses, and opens them after your yes.

### Office documents

Choose **Documents** to read a Word, Excel or PowerPoint file on this Mac. For a Word file you can edit the text and export it as a new Word copy. The original is never changed and an existing file is never replaced. The copy holds plain paragraphs, without the original's layout. Nothing is sent to an AI service.

### Safari tabs

Type `open five new blank tabs in Safari` or `open https://example.com https://example.org`. Review the destinations before approving. Each request can open up to 20 tabs. After a partial result, type `continue opening tabs` to review only destinations that have not been attempted. Check Safari yourself if a result is uncertain. Opening URLs contacts those sites.

### Safari to Word

Open up to ten pages in one Safari window. Select **Safari to Word**, paste their exact HTTPS addresses separated by spaces, choose a folder and review the list. Addresses with query strings or fragments are rejected. Only a single matching tab in the front Safari window qualifies for each address. To find it, Voxling compares the addresses of that window's tabs on this Mac. It reads the title and text of the matching tab only, and never switches tabs. If two tabs show the same address, or none does, it cannot tell which one you mean: it reads neither and says so. Voxling reads the displayed text with Safari Automation. It never asks an AI service to summarize the page. Each new DOCX contains a title, source URL and up to 48,000 characters. Existing names are skipped. Stop prevents subsequent saves once the current operation finishes. Check the chosen folder for partial results. A cloud-synced folder may upload those documents.

### What leaves the Mac

| Choice | What happens |
|---|---|
| Typed question | The selected provider receives the question. The earlier typed questions and answers of the conversation go along, until **Clear conversation** or another service is chosen. Commands that stay on the Mac do not. When the assistant uses a tool, the result goes back to the provider too, such as the address or time in it. If no installed app has the name you gave, up to six similar app names go too. The list of your apps is never sent. Settings can save short preferences to Keychain. Load or type preferences and check **Include once** for one typed request. |
| Main display | One screenshot accompanies a typed request. A live conversation can send changing frames up to once per second. Capture excludes Voxling or fails. Sharing resets after the request. Password fields, password managers, banking apps and windows that could not be checked are painted over first. |
| One window | Select a visible window for an isolated snapshot. Password fields in it are painted over. A window of a password manager or a banking app, or one that could not be checked, is refused with the reason. Inspect the preview before asking. If the selected window changes or disappears during selection, choose it again. There is no whole-screen fallback. |
| Photo or camera | One re-encoded image accompanies a typed question. The camera runs during local preview. The camera, file and single-window options use one attachment slot and disable voice and full-display sharing while attached. |
| Plan a job | The selected provider receives the words of the job. |
| Summaries in Word | The sites you approved are visited, and the selected provider receives the text of those pages. |
| Guests and email drafts | The calendar or mail service you chose receives the names, addresses and words of the draft when it opens. The people list never goes to the assistant's provider. When a name fits several people the provider gets their names for the question, and their addresses only when they have the same name; it also gets the address in a draft it asked for. |
| A video on YouTube | YouTube receives the words of the search, without a sign-in or cookies. When you did not say those words yourself, Voxling asks you before it searches. |
| Voice | The selected provider receives live audio including spoken commands. It can ask for the tools above, and it receives their results and the details of a question. A conversation ends after two quiet minutes, 10 minutes total or, with a key of your own, an estimated USD 1 of reported usage. An answer that is due, something that runs and a question that waits for your yes are not quiet. |
| Voxling key | With **Voxling** selected, everything in this table that goes to the selected provider goes to Voxling's service, `api.voxling.app`. The key check and the plan ask that service too. |
| Create image | Select an aspect ratio and review the request. After approval the selected provider receives the prompt. Preview the image in memory. Choose **Save PNG** to write it to a path you select. Cancelling an already submitted request may still incur a charge. |
| Apps | Manually connect to Todoist, Notion, Jira and Confluence, Linear or GitHub. The first four use browser sign-in. GitHub uses a personal access token. The app stores sign-in details in Keychain. Choose a tool marked read-only that also passes Voxling's policy and review its JSON arguments. They go to that service. Results are displayed as text and never forwarded automatically to a model. Use **Sign out** to forget the connection. |

Settings shows estimated AI spending today and this month. Daily and monthly limits are saved. If a configured limit is reached or cannot be checked, new paid requests are blocked. Late reports and active calls can exceed limits. Provider invoices are authoritative. The shared ledger stores model names, timestamps, token counts when available and estimated amounts under `~/Library/Application Support/Voxling/data/spending`. The Mac UI keeps transcripts and screen images in memory. A provider may retain data according to its own terms.

### The log

Voxling writes what it does to `~/Library/Logs/Voxling/voxling.log`, more strictly than on Windows: when a conversation starts and ends, which tool ran and how it ended, and what went wrong. Keys are taken out of every line, and what you say or type is not logged. Of an error only its kind, its code and its place in the program are kept, never its message, because a service may repeat your words in it. Names of devices are left out too. The file keeps about 3 MB. Settings has **Show log in Finder**, and **Copy diagnostics** for a short report: the version, macOS, the chip, the permissions and the last problems, without any text put into them.

### What is covered in pictures of the screen

One function takes every picture of the screen: the one with a typed question, the ones of a live conversation, the snapshot of one window and the one that **Find on screen** reads on this Mac. It paints flat dark grey over the following before anything else gets the picture. A photo you choose and a camera picture are your own and stay as they are.

| Covered | How the Mac knows |
|---|---|
| Password fields | macOS marks them as secure text fields. |
| Text fields for a password, PIN, code, card number or key | Their name, placeholder, help, label or identifier says so, in English, Arabic, Spanish, French or Dutch. |
| Password managers, banking and wallet apps, whole, in front or behind | The same lists as on Windows, and apps that exist only on the Mac, such as Passwords, Keychain Access, Strongbox, Banktivity and MoneyMoney. |
| macOS's own questions for a password, and the lock screen | By the part of macOS they belong to. |
| Pages of banks, payment services and password managers in a browser, the windows of password managers' extensions, and the browser's own list of passwords | The address of the page. The rule for banks and password sites is the one Windows uses for pages it does not read unasked. |

**When the Mac cannot tell, it covers more.**

- **Without the Accessibility permission no picture is taken.** Voxling asks for the permission and says why. Screen Recording alone is no longer enough, also for **Find on screen**.
- **A window that cannot be read whole is covered whole:** the app does not answer, one second was not enough for all the windows, or the app tells Accessibility nothing about what it shows, as games and some apps that draw everything themselves do. A browser window is covered until its page can be read: just after a browser has started, the first picture may show it grey, or there is no picture and Voxling asks you to try again. You will sometimes see a grey area where nothing secret was.
- **Known limit on macOS 26: a browser that has just started can stay grey for longer.** On GitHub's Macs with macOS 26 this happened once to Safari, and in two of two runs on Intel to Chrome and Edge, there for more than 20 seconds: the window was on the screen, but macOS told Accessibility of none. No password showed. Started again, Chrome and Edge were read at once. If a browser stays grey, quit it and open it again.
- **Firefox and browsers made from it are always covered whole.** On GitHub's Macs Firefox told Accessibility wrong places for its fields at first and left some out. Use Safari, Chrome or Edge when Voxling should see a page.
- **When a window that cannot be checked covers nearly the whole screen, no picture is taken.** Voxling names the app. A live conversation goes on, and the next picture is tried a second later.
- **When something moves while the picture is taken, it is taken again.** If it still moves, the windows that changed are covered whole.

**Not covered:** a secret in ordinary text, such as a note, an email or a code in a notification; one in an image or an open menu; a field that does not say what it is; the small window pictures of Mission Control; and an app or a bank that is on none of the lists. There is no switch that shows these areas, on Windows or on the Mac.

### Permissions and stopping

- **Microphone** and **Camera** are requested when those features are used.
- **Screen Recording** and **Accessibility** together enable screenshots, single-window snapshots and OCR: Accessibility is how Voxling finds the password fields to cover. **Accessibility** also enables UI inspection and reviewed input. You can request these in Settings. Reopen Voxling after changing access if macOS requires it.
- **Automation** is per application for document creation and Safari tabs. Denial should give an actionable error.
- **Input Monitoring** is used only if global shortcuts are enabled. Control + Option + Space starts voice. Press Esc twice to stop. The passive listener does not suppress input to other apps. Disable it in Settings or quit Voxling.
- In the window, use Stop or Esc. A blocked native dialog or image request may take time to return even when the result has been discarded. The optional floating orb, menu bar and live captions provide additional controls. Orb and shortcut settings reset when Voxling quits.

## Native acceptance checklist

Record the OS version, hardware, permission state and outcome for each check. Use a test account and disposable content. The offline tests exercise fakes and cannot certify these interactions.

| Area | Required observation |
|---|---|
| Packaging | On a clean profile, on an Apple Silicon and on an Intel Mac, mount the DMG, verify its checksum, launch the app and confirm no first-launch device prompts. |
| Keychain and billing | Save, replace, relaunch and remove test keys. Deny Keychain access. Verify there is no plaintext fallback. Check the cost record and both limits. |
| Voxling key | Paste a wrong key, then the right one. Check the plan, quit and start again: Voxling should be selected, with no Keychain question before you send something. Ask, talk, plan a job, make an image and a summary. Remove the key. |
| Capture | Deny access, then allow it. Check Retina scaling, a secondary display, an occluded window and a closed target. Verify Voxling and unrelated windows stay out of the chosen snapshot. |
| Covered passwords | With made-up passwords only. In Safari, Chrome, Firefox and a few ordinary apps open a sign-in form, share the screen, and look at the preview of the one-window snapshot: the field is grey and the rest is there. Show the password with the eye button. Scroll during a live conversation. Put a password manager in front, then half behind another window. Repeat on a Retina and on a second display. Take Accessibility away: no picture is taken. Open Mission Control during a live conversation. Note every window that turns grey for no reason, how long a picture takes with a large mailbox in front, and whether apps such as VS Code behave differently once Voxling has read their windows. |
| Input | Reject and approve one benign click. Change focus, move the target or take over the mouse before dispatch. Check duplicate labels, secure fields and permission revocation. |
| Productivity | Test macOS Automation denial, a missing app, installed iWork and Office versions, and localized Notes accounts. |
| Jobs | Approve and refuse steps of a chain. Press Stop during a step. Check that "is open" matches what is on the screen, and that a missing app stops the job. |
| Calendar | Import an `.ics` draft and check its day, time and time zone. Open a draft in Google Calendar, Outlook and Teams, once with two guests, and check that both addresses arrive in the form. |
| Email drafts | Open one in Mail, in Gmail and in Outlook on the web, with Arabic text too. Check every field. Send nothing. |
| People by name | Save two made-up people at example.com in Latin letters and one in Arabic letters. Ask by voice for a Google Calendar event with two of them, once in Arabic and once in English: no address is asked for. Save a second person with the same first name: both are named, and "the first one" is enough. Ask for somebody who is not saved. Save and send nothing. |
| YouTube | Ask for the latest interview with somebody well known, in English and in Arabic. The question names the video and its date. After your yes Safari shows that video's own page. Compare it with YouTube's own list. Ask for a video by its subject too. |
| Summaries | Summarize three stories of a real news page into one file and into separate files. Open them in Word and in Pages. |
| Safari links | Read stories and search results on a few real pages. Compare the listed addresses with the page. |
| Documents | Open the exported copy in Word and in Pages. |
| Languages | In all five languages look for cut-off text, Yes and No in the dialogs, and the right-to-left layout in Arabic. |
| First steps | Remove every saved key, quit and open Voxling again. Paste the key, press **Allow** for each permission, quit when Voxling says so and open it again: the key and the permissions are still there. |
| Voice with a Voxling key | Press **Start talking** in English and in Arabic and ask a question. Preview 2 connected on a real Mac. If it fails, note the exact sentence and run `/Applications/Voxling.app/Contents/MacOS/Voxling --voice-check` in Terminal: it needs no key and shows none. |
| Voice and camera | Talk, interrupt and let it answer, with the speakers and with headphones. Cough and laugh while it speaks: it should pause and go on. Check that the captions keep pace with the voice. Ask for an app in your own words, also one that is not Apple's: it opens and the voice goes on. Ask for one that is not installed: the assistant says so. Ask for a calendar event, say "yes" after the question once and press No once. Say "okay" while Voxling still works or still asks: nothing may run, and it asks again. Do this in English and in Arabic, with the speakers and with headphones, and note how often a clear "yes" after the question is not taken. Leave a question open for a minute: the voice must still be there. With the speakers, check that no line of Voxling's own shows as yours. Take a photo with the camera and with an iPhone as camera. Exercise denial, device disconnect, interruption during playback, network loss, double Esc, Stop and Cmd+Q. Verify microphone and camera indicators turn off. |
| Providers and services | Test each provider with a disposable question, review the exact attachment, then test MCP refusal, reconnect, sign-out and read-only restrictions. |
| Log | In Settings press **Show log in Finder** and **Copy diagnostics**. Read both: no key and none of your words. |
| Distribution | Verify Developer ID signature, notarization acceptance and stapling before external beta distribution. Keep signing material out of the repository. |

## Tests on a real Mac

On 29 December 2026 one person tried the first 0.6.7 preview on an Apple Silicon MacBook Air with macOS 26, with a Voxling key.

- Worked: opening two apps in one job, a question about the shared screen, and a Safari page summarized in Word.
- Voice did not start, in English and in Arabic: "The connection to Voxling's service was lost." The app trusted no certificates for voice on a Mac without the Python it was built with. Typed questions bring their own. Preview 2 uses the same ones for voice.
- A pasted calendar sentence was refused, because of a line break that the field does not show. Preview 2 reads it, and takes time, title and calendar in any order.
- They found the window hard to use. Preview 2 has a new one.

Later that day they tried preview 2 on a MacBook with macOS 26 and a Voxling key.

- Worked: voice connects, the window, the orb and its captions, and opening Safari by voice.
- Voice explained how to do things instead of doing them, and named a review that was not there. Preview 3 acts, and the review is gone.
- Every spoken answer stood in the window twice, and once a line of Voxling's own stood there as the user's. Preview 3 writes an answer once and leaves such a line out.
- Voice ended by itself after a quiet minute, also while something was still due. Preview 3 waits two minutes and does not count that time.
- Typed requests needed the exact words, forgot the question before, and showed the marks of the formatting. Preview 3 changes all three.

Previews 3 and 4 have not been tried on a real Mac yet. Preview 4 finds saved people by the name you say, and opens a video on YouTube by its own address.

## Remaining gaps

**The camera has never been tried on a Mac with one.** The app no longer carries FFmpeg, Qt's usual way to the camera, and uses macOS's own. GitHub's Macs have no camera: they only show that this part loads.

The table at the top lists what the Mac does not have. A successful simulated test run does not establish that a feature works on a real Mac.

**What a GitHub Mac cannot show.** It has no microphone or loudspeaker, no permission for Input Monitoring, nobody to answer a permission prompt, no Retina or second display, no signed-in Safari, calendar or mail, and no Gatekeeper check of a downloaded app. Those are the rows of the checklist above.

[One workflow](../.github/workflows/macos-tests.yml) runs the whole test suite on an Apple Silicon and an Intel Mac with macOS 15 and on an Apple Silicon Mac with macOS 26. On the screen of each, and of an Intel Mac with macOS 26, it checks that made-up passwords are covered, from the moment a browser starts. [The other](../.github/workflows/macos.yml) builds and checks a disk image on each and keeps it and its SHA-256 checksum for seven days. It does not publish a release. The development DMG uses ad-hoc signing. [Build instructions](../packaging/macos/README.md) also cover optional local signing and notarization.
