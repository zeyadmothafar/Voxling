<p align="center">
  <img src="docs/assets/voxling-banner.png" alt="Voxling. Just say it. Your PC does it. Free and open source, for Windows 10 and 11." width="100%">
</p>

# Voxling

> **Apple Silicon preview** · [Mac setup, supported features and native test checklist](docs/macos-preview.md)

**Tell your PC what to do. Voxling sees the screen and does it.**

Website: [voxling.app](https://voxling.app)

[![Tests](https://github.com/zeyadmothafar/Voxling/actions/workflows/tests.yml/badge.svg)](https://github.com/zeyadmothafar/Voxling/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Windows 10 and 11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4.svg)
![Python 3.11](https://img.shields.io/badge/python-3.11-3776AB.svg)

Voxling is a free, open-source assistant for Windows 10 and 11. Press a key and
talk. Voxling listens, looks at your screen, answers out loud, and clicks, types
and opens things for you. Or it just shows you where to click.

> **Early preview.** Voxling works end to end and has thousands of automated
> tests, but few people have used it yet. It starts **In the background**: it
> does the job for you and asks before risky steps, such as sending, deleting
> or paying. To try it safely first, pick **Practice** during setup or any time
> later: it shows what it would do and changes nothing. See
> [What's tested](#whats-tested-and-known-limits).

## What Voxling does

- **Talks with you.** A live voice conversation you can interrupt, with an orb
  on screen. You can also type, or hold a key to talk.
- **Works your way.** Four modes, from "change nothing" to "use my mouse".
- **Does jobs directly.** Files, Excel, Word, PowerPoint, Outlook drafts,
  system settings, media and YouTube, the web, sorting your desktop, and
  commands (it asks first).
- **Works in your apps.** Connect Todoist, Notion, Jira and Confluence, Linear
  or GitHub, and Voxling uses the app's own actions.
- **Makes pictures** with Gemini or OpenAI and puts them in your slides.
- **Remembers what you like**, on your PC only.
- **Looks through your camera** when you ask. The camera is off until you
  turn it on.
- **Speaks your language.** Screens in English, Arabic, Spanish, French and
  Dutch. In Arabic it follows your dialect.
- **Says "done" only when it checked.** You see **Done ✓ (checked)** or
  **Finished, not confirmed**.
- **Shows what it costs**, and stops at the limit you set.
- **Sees only what you allow.** Share one window instead of the whole screen,
  and choose which apps Voxling may use.
- **Shows what it changed, and undoes it.** Every job ends with a short
  receipt. Say "undo that" to put back what can be put back.
- **Remembers routines.** Save a job as a workflow ("save that as my morning
  routine") and run it again by voice.
- **Keeps private conversations private.** In private mode nothing is saved on
  your PC, and "this PC only" keeps everything off the internet.

## Get started

You need:

- Windows 10 version 2004 or newer, or Windows 11, 64-bit.
- A key from **Google Gemini** ([get one](https://aistudio.google.com/apikey),
  free tier available) or **OpenAI**
  ([get one](https://platform.openai.com/api-keys)). Other services work for
  typed requests; see [Models and keys](#models-and-keys).
- A microphone. With speakers, Voxling removes its own voice from what the microphone hears, so you can interrupt it at a normal voice; headphones work too.

### Download for Windows

1. Download **Voxling-Setup-*version*.exe** from the
   [latest release](https://github.com/zeyadmothafar/Voxling/releases/latest),
   or from [voxling.app](https://voxling.app).
2. Open it. The installer is signed, and Windows shows **IDEALYZE LLC** as its
   publisher. A new version may still get the blue **"Windows protected your
   PC"** notice until enough people have downloaded it: choose **More info**,
   then **Run anyway**.
3. Choose **Install**. Voxling installs for you only and never asks for
   administrator rights.
4. Voxling starts and opens its setup. Later, start it from the Start menu.

**Mac (preview):** the same release has two disk images, one for Apple Silicon
and one for Intel. Their automated tests pass, but nobody has used the Mac
version on a real Mac yet, it is not signed by Apple (open it through **System
Settings > Privacy & Security > Open Anyway**), and it does not have every
Windows feature.

### Run from source

You need [Python 3.11](https://www.python.org/downloads/windows/) (64-bit) and
[Git](https://git-scm.com/download/win). Open **PowerShell** and run these
commands one at a time.

1. Get the code:
   ```powershell
   git clone https://github.com/zeyadmothafar/Voxling.git
   ```

2. Go into the folder:
   ```powershell
   cd Voxling
   ```

3. Make a private Python environment:
   ```powershell
   py -3.11 -m venv .venv
   ```

4. Install Voxling:
   ```powershell
   .venv\Scripts\python -m pip install -e .
   ```

5. Start it:
   ```powershell
   .venv\Scripts\voxling
   ```

If PowerShell does not know `py`, reinstall Python from python.org and keep
**py launcher** ticked.

Optional: put a Voxling shortcut on your desktop.

```powershell
.venv\Scripts\voxling --shortcut
```

To build the installer yourself, see [packaging/README.md](packaging/README.md).

### First start

A short setup opens the first time:

1. **Language.** Pick the language of Voxling's screens.
2. **Welcome.** Optional: **Try it without a key** plays a short practice run.
   Nothing on your screen changes.
3. **What Voxling sends.** Read what leaves your PC, and accept.
4. **Your key.** Paste your key and press **Test**. Keys are kept in Windows
   Credential Manager, never in a file.
5. **Sound.** Check that Voxling hears you.
6. **How should Voxling start?** **In the background** (recommended) does it
   for you and asks before risky steps. **Practice** shows what it would do and
   changes nothing. **Show me how** points, and you click. Below, choose
   whether Voxling may use your mouse and your camera (both off to start).
7. **Your preferences.** Whether Voxling may use your saved preferences and
   recent conversations in its answers (yes to start). They stay on this PC;
   only the parts that matter go to the AI model with your request. Setup also
   says where history is kept and how to turn it off or clear it.
8. **You're ready.** How to talk and stop, and three things to say first.

Setup asks once. To see it again, use **Settings > About > Show me around
again**; to change an answer, use the panel or **Settings**.

Voxling then sits in the system tray, with a small orb at the bottom of the
screen.

### Check your setup

If something does not work, run the check. From source:

```powershell
.venv\Scripts\voxling --doctor
```

With the download:

```powershell
& "$env:LOCALAPPDATA\Programs\Voxling\voxling-cli.exe" --doctor
```

It checks the screen, accessibility, the stop shortcut, key storage, the
microphone, the speaker, text recognition, Office, app connections and your
key. Each problem comes with a plain fix.

To try Voxling without a key, run a scripted practice conversation. Nothing
leaves your PC:

```powershell
.venv\Scripts\voxling --live --provider demo:
```

## Using Voxling

### Talking

| To | Do this |
|---|---|
| Start or end a conversation | Press `Ctrl` + `Win`, or click the orb. |
| Interrupt Voxling | Just start talking. |
| Type instead | Press `Ctrl` + `Alt` + `Space`, or right-click the orb. |
| Stop everything | Press `Esc` twice. |
| Answer "Allow?" | Say "yes" or "no", or click. No answer means no. |
| Change settings | Right-click the tray icon, then **Settings**. |

Prefer to hold a key while you speak? Choose **Settings > Conversation > How
you talk > Hold to talk**.

A conversation ends by itself after a minute of silence or 20 minutes in
total. Change both in **Settings > Conversation**.

Things to try. To be sure nothing changes, switch to **Practice** first:

- "Open Notepad and write a shopping list with eggs and milk."
- "What is on my screen right now?"
- "Show me where the Wi-Fi settings are."

### The four modes

Voxling starts **In the background** unless you pick another mode in setup.
Switch any time in the panel under **How Voxling works**.

| Mode | What happens | Your pointer |
|---|---|---|
| **In the background** (default) | Voxling presses buttons and fills fields through Windows accessibility and its skills. It asks before risky steps. You keep working. | never moves |
| **Practice** | Voxling shows what it would do and changes nothing. Nothing is saved. | untouched |
| **Show me how** | Voxling points and explains. You do the clicking. | untouched |
| **Use my mouse** | Voxling uses the real mouse and keyboard, like a person. | moves |

When a background step needs the real mouse, Voxling asks once per session by
default. Change this in **Settings > Safety > When a step needs your mouse**.

### Quick commands

Short commands such as "scroll down", "new tab", "volume up", "mute" or
"press ctrl+s" run at once, without asking a model. They work in English,
Arabic (Modern Standard, Egyptian, Gulf and Levantine), Spanish, French and
Dutch, for example "ارفع الصوت" or "ferme l'onglet". A longer request goes to
the model as usual.

### Share only one window

To let Voxling see just one app, click that window, then choose **Share only
this window** from Voxling's tray menu or the panel. You can also say "only
look at Excel". An orange outline shows what Voxling sees. Everything else is
greyed out, and Voxling cannot click outside that window.

In **Settings > Apps** you set each app to **Allowed**, **Ask first** or
**Blocked**, and can hide a blocked app from Voxling completely. Password
managers and banking apps start at **Ask first**. The setting follows the
program itself, also when you say "close this window" or "open that file", and
a blocked browser is neither opened nor read.

### Spending limits

Voxling uses your own key, so you pay the AI service directly. While you talk,
a small line shows an estimate of the cost so far. (With a Voxling key you see
how much of the month's plan is used instead.)

In **Settings > Spending** you see today's and this month's costs and set
limits per conversation ($1.00 by default), per day and per month. At 80% of
a limit Voxling tells you. At a conversation's limit it asks, aloud and by the
orb, whether to raise it (it doubles, by $5 at most) and keep going; say yes,
or the conversation ends politely. That raise is for that conversation only.
At a daily or monthly limit it ends the conversation or task and starts
nothing paid until you raise the limit in Settings or the period ends. Models
on your own PC cost nothing.

These are estimates. Your provider's bill is the final word.

### Receipts and undo

Every job ends with a short receipt: what changed (with a check mark when
Voxling read the change back), what was not done and why, and where to find the
result. It shows in the panel and in History.

Say or type "undo that", or press **Undo** on the receipt, to reverse the last
job's changes: moved, renamed, copied or deleted files, the desktop's icon
layout, volume, dark mode, power plan, Wi-Fi, Bluetooth and brightness, window
positions, and Excel, Word and PowerPoint changes (Voxling keeps a copy just
before it changes an open document, and asks before restoring it). Sent
messages, typing in other apps, web actions and commands can't be undone; the
receipt says so.

### Workflows

Say "save that as my morning routine" after a job, or describe one: "make a
workflow called Monday that opens Excel, then opens budget.xlsx". Later say
"start my morning routine", or "شغّل روتين الصباح". Each step goes through the
usual safety checks, so risky steps still ask. Say "practice my morning
routine" to rehearse it without changing anything.

**Settings > Workflows** lists them, with an editor, three starters (Start my
workday, Tidy my desktop, End of day), and import and export. Workflows never
run on a schedule.

### Private conversations

Turn on private mode from the tray menu, the shield in the panel, or by saying
"private mode" (or "وضع خاص"). While it is on, Voxling saves no history, reads
and writes no memory, keeps no request text in its log, and forgets everything
when the conversation ends. The conversation itself still goes to the AI service
that holds it.

Choose **Private and on this PC only** to keep everything on your PC. That
needs a model running on your PC (see [Models and keys](#models-and-keys));
online conversations, checks, pictures, web search, reading or opening a web
page by its address, installs, commands that ask another computer (such as
ping), and connected apps are then refused. A program a command starts can still
go online by itself, so read a command before you allow it. A
conversation still works when it runs wholly on your PC: a local model, Whisper
or a speech server on your PC, and Windows voices.

## Models and keys

Pick a service in **Settings > Your key**. A model is written `vendor:model`.

> **Voxling key (coming).** The same page has a **Voxling key** choice: one key
> from a Voxling subscription that covers everything, with no account at an AI
> service of your own. Voxling's service is not online yet, so there are no
> Voxling keys to buy so far. Using your own key, as described below, stays
> free and works exactly as before.

| Service | Example | Live conversation | What hears you when you hold to talk |
|---|---|---|---|
| Google Gemini (default) | `gemini:gemini-4-hydrogen` | yes, Gemini Live | your Gemini key |
| OpenAI | `openai:gpt-6.1-terra` | yes, OpenAI Realtime | your OpenAI key |
| Anthropic (Claude) | `anthropic:claude-opus-5-5` | yes, slower: Whisper or a Groq key hears, Windows voices speak | another saved key (OpenAI, Groq, Gemini or OpenRouter), or Whisper on your PC |
| OpenRouter | `openrouter:<model>` | yes, slower: OpenRouter's Whisper hears, Windows voices speak | your OpenRouter key |
| Groq | `groq:<model>` | yes, slower: Groq's Whisper hears, Groq's voices speak (English, Arabic) | your Groq key |
| Ollama (on your PC) | `ollama:<model>` | yes, slower: Whisper or a speech server on your PC, Windows voices | another saved key (OpenAI, Groq, Gemini or OpenRouter), or Whisper on your PC |
| LM Studio (on your PC) | `lmstudio:<model>` | yes, slower: Whisper or a speech server on your PC, Windows voices | another saved key (OpenAI, Groq, Gemini or OpenRouter), or Whisper on your PC |
| OpenAI-compatible server | `openai-compatible:<model>` plus its address | yes, slower, as Claude | another saved key (OpenAI, Groq, Gemini or OpenRouter), or Whisper on your PC |

Hold-to-talk works with every service: the last column says what turns your
speech into text. The Windows installer does not include Whisper, so Whisper
inside Voxling needs a run from source with the `local-voice` add-on. With the
installed app, hold-to-talk needs an OpenAI, Groq, Gemini or OpenRouter key. A
speech server on your PC can hear you in conversations; for hold-to-talk,
Settings has no choice for one yet. Pick what hears you when you hold to talk in
**Settings > Voice > Speech to text**.

What each is for:

- **Gemini** is the easiest start: one key covers conversations, reading the
  screen, voice input and pictures. Only Gemini conversations can search the
  web for current facts.
- **OpenAI** also covers everything with one key, using OpenAI Realtime for
  conversations.
- **Every other service** talks too: Voxling hears you with a speech-to-text
  service, the model answers in writing, and a voice reads it out, one sentence
  at a time. That is slower than Gemini or OpenAI, which hear and speak in one
  step. Choose what hears you and what speaks in **Settings > Conversation >
  Who holds conversations**; with a saved Gemini or OpenAI key you can also
  pick Gemini Live or OpenAI Realtime there.
- **Local models** (Ollama, LM Studio) keep typed requests and conversations on
  your PC. A conversation hears you with Whisper on your PC or a speech server
  on your PC (such as [Speaches](https://speaches.ai), which runs Whisper and
  voices) and answers with Windows voices, so nothing leaves your PC.
  Hold-to-talk stays on your PC when you pick an **On this PC** choice in
  **Settings > Voice > Speech to text**. **Automatic** uses a saved OpenAI,
  Groq, Gemini or OpenRouter key first, and your recording then goes to that
  service. For Whisper inside Voxling, run it from source and install the local
  add-on:

  ```powershell
  .venv\Scripts\python -m pip install -e ".[local-voice]"
  ```

The model must be able to read images. With a local model, click **Open the
guide** in **Settings > Your key**: it checks what your PC can run and can
download a model for you.

| Your PC | Ollama | LM Studio |
|---|---|---|
| 8 GB of memory, no graphics card | `qwen3-vl:4b` | `qwen/qwen3-vl-4b` |
| 16 GB of memory or an 8 GB graphics card | `qwen3-vl:8b` | `qwen/qwen3-vl-8b` |
| A graphics card with 24 GB or more | `qwen3.8:27b` | `qwen/qwen3.8-27b` |

Small local models misread screens more often and are slower.

## App connections

Voxling can work inside apps through their official MCP servers. "Add buy milk
to Todoist" then uses Todoist's own action instead of clicking through its
screens.

| App | How you sign in |
|---|---|
| Todoist | In your browser |
| Notion | In your browser |
| Jira and Confluence | In your browser |
| Linear | In your browser |
| GitHub | A personal access token |

To connect, open **Settings > Connections** and press **Connect** next to the
app. If the app later refuses the sign-in, the button shows **Sign in again**
or **Replace key**.

The download includes connections, and so does a source install (`pip install -e .`).
A source install made before they were included shows **Add connections** on that page,
which installs the missing part with one click.

Actions that only read run without asking. Anything that sends, deletes,
pays or changes your account asks first. Practice mode never calls an app.
Sign-ins are kept in Windows Credential Manager. To add other servers, turn on
**Let me add my own servers** and read the warning.

Voxling can also ask the AI apps on your PC: ChatGPT (Codex), Claude (Claude
Code), Antigravity and Grok Build (formerly Cursor). Say "Ask Claude …" or "Ask
Grok …" ("Ask Cursor …" works too). Voxling needs each app's command-line tool.
When only the desktop app is installed, its card under **AI assistants on this
PC** says so, and **Get it** opens the official install page. Each app runs in a
read-only or ask-first mode, and Voxling asks you once before it first runs.

Details: [docs/connections.md](docs/connections.md).

## Privacy and safety

- **`Esc` twice stops everything**, in every mode, and releases any key Voxling
  was holding.
- **Your input wins.** Move the mouse or type while Voxling is driving and it
  stops.
- **It asks first** before sending, deleting, paying, entering passwords or
  changing system settings. No answer means no.
- **Password fields are never read** on Windows. Pictures of the
  screen have password fields, password managers and banking apps painted over, on
  Windows and in the Mac preview. On a Mac this is new: still close anything
  sensitive before you share the screen.
- **Windows running as administrator are refused**, not half-controlled.
- **No telemetry.** Voxling collects nothing about how you use it: no usage
  statistics and no crash reports. With your own key or a model on your PC,
  nothing goes to its makers at all. With a Voxling key, your requests pass
  through Voxling's service to be answered, and only for that.

### Allow everything (expert)

**Settings > Safety > Allow everything (expert)** makes Voxling stop asking
before ordinary risky actions. Only its warning turns it on: you tick "I
understand", wait a few seconds and press **Yes, allow everything**. Saying
"allow everything" or "stop asking me" only opens that warning. You choose
**Until Voxling closes** (the default) or **Always**. While it's on, a lightning
bolt sits on the orb and an **Allow everything** tag at the top of the panel.
Turn it off from the tray menu, in Settings, or by saying "ask me first
again".

While it's on, Voxling doesn't ask before using your mouse and keyboard,
clicking and typing, running commands, the Run dialog and shells, deleting
(to the Recycle Bin), closing apps, changing Windows settings, sending
ordinary messages and emails, or editing Office documents. It doesn't ask to
use your mouse either. Each of those steps is marked **Done without asking
(Allow everything)** in its receipt and in History.

It still asks every time before:

- **money:** paying, ordering, checkout and payment pages, card and bank
  numbers, wallets and crypto, subscriptions, billing and invoices, banking
  apps;
- **passwords and codes:** password fields, PINs, one-time codes, keys and
  tokens, password managers, sign-in pages, and network shares (opening one
  sends your Windows sign-in);
- **personal data leaving your PC:** messages or forms with ID, passport,
  health or bank details, uploads, attachments and sharing, and data or files
  sent to an online service;
- **security:** Windows Security, antivirus and the firewall, user accounts and
  administrator rights, erasing for good (commands and Shift+Delete skip the
  Recycle Bin), formatting and encrypting drives;
- **programs and power:** installing, updating or removing programs, and
  shutting down or restarting the PC;
- anything it can't place, such as a command that runs Python or another script.

`Esc` twice, your own mouse and keyboard, **Blocked** and **Ask first** apps,
sharing one window, Practice, spending limits and the refusal of
administrator windows all work as before. Detection is by window titles,
button and field names, typed text and command lines, so it can miss
something that's labelled in an unusual way. Use it only while you watch.

### What leaves your PC

- **In a conversation:** your voice, pictures of your screen (or the shared
  window, or the camera when you ask), and Voxling's tool results go to Google
  or OpenAI, whichever runs the conversation. Voxling does not save the audio.
  With any other service or a local model, the conversation goes to that model
  and to what hears and speaks for it, which Settings > Conversation names. A
  request of several steps is done by the service you chose, never by another
  one whose key is still saved.
- **Typed and hold-to-talk requests:** go to the service you picked, or stay
  on your PC with a local model. The recording of a hold-to-talk request goes
  to the service that turns it into text, or stays on your PC with Whisper
  there (see [Models and keys](#models-and-keys)).
- **Memory:** your preference notes and history stay on your PC. Setup asks
  once whether the AI may use them (yes to start). With **Settings > Privacy >
  Let the AI use my memory** on, the model in use gets your notes, and
  matching earlier conversations when you refer to one. Turn it off to keep them
  from cloud models.
- **History** is saved as ordinary, unencrypted files in
  `%LOCALAPPDATA%\Voxling\`. Turn it off with **Settings > Privacy > Keep a
  history of requests**, or delete it with **Clear history**.
- **Keys** live in Windows Credential Manager only.

| What | Where |
|---|---|
| Settings | `%APPDATA%\Voxling\settings.json` (its copy: `settings.json.bak`) |
| History, memory, spending and logs | `%LOCALAPPDATA%\Voxling\` |
| Keys and sign-ins | Windows Credential Manager, entries starting with `Voxling:` |

A model can misread the screen and do the wrong thing. Keep confirmations on
(and Allow everything off), and don't leave Voxling running unattended on
anything you can't afford to lose.

To report a security problem, see [SECURITY.md](SECURITY.md).

## What's tested and known limits

More than 16,000 automated tests run on Windows on every push and before every
release. The maintainer also uses Voxling on a real Windows 10 PC with two
displays at different scaling. These have been used for real:

- spoken live conversations on a real microphone, including interrupting;
- real Excel, Word and PowerPoint jobs on screen;
- the real mouse in **Use my mouse** mode;
- the orb and the glass windows on a real screen.

Not verified yet:

- Windows 11;
- macOS: a preview is built and tested on GitHub's Apple Silicon and Intel
  machines (branch `macos/preview`), but nobody has used it on a real Mac yet;
- apps running as administrator, games, and remote desktop;
- real sign-ins to the connected apps (tested against a stand-in server);
- a signed installer (see [docs/code-signing.md](docs/code-signing.md)).

Known limits:

- **In the background depends on the app.** It works where the app exposes
  its controls to Windows accessibility. Otherwise Voxling asks to use your
  mouse for that step.
- **Fast games are out of reach.** Voxling sees about one frame a second.
  Exclusive full-screen games and protected video look black to it.
- **Arabic spoken replies** outside a live conversation need an Arabic voice
  installed in Windows (Settings > Time & Language > Speech).
- **Offline conversations need more setup.** With a local model, typing and
  hold to talk work out of the box; a live conversation also needs speech on
  your PC (see [Models and keys](#models-and-keys)).

Bug reports with the output of `voxling --doctor` are very welcome.

## Update and uninstall

**Download:** Voxling tells you when a new version is out (turn this off in
**Settings > About**). Run the new installer; your settings and keys stay. To
remove Voxling, open Windows **Settings > Apps > Installed apps**, find
**Voxling** and choose **Uninstall**.

**From source:** update with these two commands.

```powershell
git pull
```

```powershell
.venv\Scripts\python -m pip install -e .
```

To remove it, quit Voxling from the tray, delete the folder, then delete
`%APPDATA%\Voxling`, `%LOCALAPPDATA%\Voxling` and the `Voxling:` entries in
Windows Credential Manager.

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the
setup, the tests and the safety rules. How the code fits together is in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and changes are listed in
[CHANGELOG.md](CHANGELOG.md).

## Licence

Voxling's own code is MIT. See [LICENSE](LICENSE). The download also contains
Python, Qt and other packages under their own open-source licences, and
Microsoft's runtime files. Qt and PySide6 are used under the LGPL v3. [NOTICE](NOTICE)
lists them all with their versions, says where Qt's source code is, and how to run
Voxling with your own Qt. In the app: Settings > About > Open-source notices.
