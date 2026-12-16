<p align="center">
  <img src="docs/assets/vayke-banner.png" alt="Vayke. Say it. Watch it happen. Open-source voice control for Windows." width="100%">
</p>

# Vayke

**Tell your PC what to do. Vayke sees the screen and does it.**

Vayke is an open-source voice-and-screen agent for
Windows 10 and 11. Press a key and just talk. Vayke listens, looks at your
screen, answers out loud, and clicks, types and opens things for you, or simply
shows you where to click.

> **Status: early preview (0.1.0).** The core works end to end and is covered by
> tests, but it has had very little real-world use. Start in **Practice** or
> **Show me how** mode and read [What is and is not tested](#what-is-and-is-not-tested).

## What it does

- **Talk to it like a person.** Press `Ctrl` + `Win` (or click the orb) to
  start a conversation and press it again to end. Vayke hears when you start
  and stop speaking, answers aloud, and you can interrupt it mid-sentence.
  It keeps working while you keep talking. See [Live conversation](#live-conversation).
- **Or type.** Press `Ctrl` + `Alt` + `Space` and type what you want. If you
  prefer hold-to-talk, switch to it in Settings > Conversation.
- **Four ways to work**, switchable at any time:

  | Mode | What happens | Your pointer |
  |---|---|---|
  | **Practice** | Vayke shows what it would do and changes nothing. | untouched |
  | **Show me how** | Vayke points, circles and explains; you do the clicking. | untouched |
  | **In the background** | Vayke presses buttons and fills fields through Windows accessibility, inside the target app. You keep working. | never moves |
  | **Use my mouse** | Vayke uses the real mouse and keyboard, like a person. Works in almost any app. | moves |

- **A companion on screen** shows what Vayke is looking at, what it is about to
  do, and what it says. It never takes focus and never blocks your clicks.
- **Background skills.** 88 things Vayke does directly, with no window to
  click through: create and fill Excel workbooks, write Word documents and
  PowerPoint slides, prepare Outlook drafts (never sent), find, move, zip and
  recycle files, change volume, brightness, Wi-Fi, Bluetooth and dark mode,
  control media, arrange windows, open sites and searches, and run commands
  without a window. Commands are shown to you first, and dangerous ones are
  always refused. Turn skills off in Settings > Safety.
- **Instant commands.** "Scroll down", "new tab", "press ctrl+s" run straight
  away without calling a model.
- **Your choice of model.** Gemini (default), GPT, Claude, OpenRouter, Groq, a
  local model through Ollama or LM Studio, or any OpenAI-compatible server.
- **Spoken replies** with the voices already installed in Windows.
- **Speak or type in your own language.** The interface is in English, Arabic
  (right to left), Spanish, French and Dutch, and follows your Windows language
  unless you pick one in Settings > General.

## Live conversation

A live conversation is one continuous call with Google's Gemini Live model. It
hears your microphone, sees your screen about once a second, speaks back, and
acts through Vayke's own tools, which go through the same safety checks as
everything else.

- **One key.** A Gemini key covers the conversation, the screen checks and
  typed requests. Nothing else to set up.
- **It works on its own, and asks before anything risky.** Sending, deleting,
  paying and typing passwords need your yes. You can say "yes" out loud or
  click. Vayke only accepts a spoken yes that its own code heard from you after
  it asked, so the model cannot approve its own request.
- **It ends by itself.** A conversation costs money while it is open, so it
  closes after a minute of silence (you can change this) and never runs longer
  than 20 minutes. `Esc` twice ends it at once.
- **Headphones are best.** With speakers, Vayke has to ignore its own voice, so
  to interrupt it you need to speak up clearly. With headphones you can
  interrupt at any volume. Vayke guesses which you have; you can set it in
  Settings > Conversation.
- **What it costs.** Google bills Gemini Live per minute of audio and per
  screen frame, and every reply re-reads the conversation so far, so long,
  busy conversations cost more per minute than short ones. As a guide, expect
  roughly $0.10 to $0.30 for three minutes and $0.25 to $0.90 for five; a free
  tier exists. The panel shows the running time and an estimate.
- **What leaves your PC.** While a conversation is on: your microphone audio
  and screenshots of the display you are working on go to Google. When it is
  off, nothing is sent. Vayke never records or stores the audio.

## Safety

- **Press `Esc` twice to stop.** It works in every mode, at any moment, and
  releases any key or button Vayke was holding.
- **Your input wins.** Move the mouse or type while Vayke is driving and it
  stops.
- **It asks first** before anything that cannot be undone: sending, deleting,
  paying, entering credentials, changing system settings. No answer means no.
- **Password fields are never read**, and Vayke never types into one without
  asking.
- **Windows running as administrator are refused**, not half-controlled.
- **No telemetry.** Vayke sends nothing to its makers. Your screen and voice
  go only to the AI service doing the work: Google for live conversations, and
  the provider you picked for typed and hold-to-talk requests. With a local
  model (Ollama, LM Studio) typed and hold-to-talk requests stay on your PC,
  and live conversations are off, because they always go through Google. Keys
  live in Windows Credential Manager, never in a file. Run history stays on
  your disk, with secrets such as passwords and keys removed, and holds no
  screenshots unless you turn that on.
- **Vayke's own windows are invisible to its screenshots**, so the model never
  sees or clicks Vayke itself.

Vayke is a tool that can control your computer. A model can misread the screen
and do the wrong thing. Keep confirmations on, and do not leave it running
unattended on anything you cannot afford to lose.

## Get started

### What you need

- Windows 10 version 2004 or newer, or Windows 11.
- [Python 3.11 or newer](https://www.python.org/downloads/windows/). In the
  installer, tick **Add python.exe to PATH**.
- [Git](https://git-scm.com/download/win), to download Vayke.
- A free **Google Gemini key** for conversations:
  [aistudio.google.com/apikey](https://aistudio.google.com/apikey). Google has a
  free tier; see [What it costs](#live-conversation).
- A microphone. Headphones make interrupting Vayke easier.

### Install

Open **PowerShell** and run these one at a time:

```powershell
git clone https://github.com/zeyadmothafar/Vayke.git
```

```powershell
cd Vayke
```

```powershell
py -3.11 -m venv .venv
```

```powershell
.venv\Scripts\pip install -e .
```

To start Vayke with a double-click, put a shortcut with the Vayke icon on your
desktop:

```powershell
.venv\Scripts\vayke --shortcut
```

There is no installer yet; that is planned.

### First start

```powershell
.venv\Scripts\vayke
```

A short setup opens:

1. **Language.** Pick the language of Vayke's screens, or follow Windows.
2. **What Vayke sends.** Read and accept what goes to Google while you use it.
3. **Your key.** Paste your Gemini key and press **Test**. Keys are kept in
   Windows Credential Manager, never in a file.
4. **Listening and acting.** Allow Vayke to listen during a conversation and to
   use your mouse and keyboard when a job needs it, or choose **Not now** and it
   will ask each time.
5. **Try it.** Watch a short practice run. Nothing on your screen changes.

Vayke then lives in the system tray, and a small glass orb rests at the bottom
of your screen.

### Using it

| To | Do this |
|---|---|
| Start a conversation | Press `Ctrl` + `Win`, or click the orb. Then just talk. |
| End it | Press `Ctrl` + `Win` again, click the orb, or stay quiet for a minute. |
| Interrupt Vayke | Start talking while it speaks. |
| Type instead | Press `Ctrl` + `Alt` + `Space`, or right-click the orb. |
| Stop everything at once | Press `Esc` twice. |
| Choose how it acts | In the panel, open **How Vayke works**: Practice, Show me how, In the background, or Use my mouse. |
| Answer "Allow?" questions | Say "yes" or "no", or click the prompt. No answer means no. |
| Change settings | Right-click the tray icon, then **Settings**. |

Things to try first, in **Practice** mode so nothing really changes:

- "Open Notepad and write a shopping list with eggs and milk."
- "What is on my screen right now?"
- "Show me where the Wi-Fi settings are."

Then switch to **In the background** or **Use my mouse** when you are
comfortable.

### Check your setup

```powershell
.venv\Scripts\vayke --doctor
```

This checks the screen, accessibility, the stop shortcut, key storage, the
microphone, the speaker and your key, and tells you how to fix what is missing.

### Try it without a key

```powershell
.venv\Scripts\vayke --live --provider demo:
```

A silent, scripted practice conversation: the orb listens, reads the screen and
answers in captions. Nothing leaves your PC. For a scripted typed request:

```powershell
.venv\Scripts\vayke --provider demo: --mode dry-run --ask "show me what you can do"
```

### Update

```powershell
git pull
```

```powershell
.venv\Scripts\pip install -e .
```

### Uninstall

Quit Vayke from its tray icon, delete the `Vayke` folder, then remove its data:
`%APPDATA%\Vayke` (settings), `%LOCALAPPDATA%\Vayke` (history and logs), and
the entries starting with `Vayke:` in Windows Credential Manager.

## Models

Pick one in **Settings > Your key**. A model is written `vendor:model`.

| Provider | Example | Key | Voice input on the same key |
|---|---|---|---|
| Google (Gemini) | `gemini:gemini-4-hydrogen` (default) | [aistudio.google.com](https://aistudio.google.com/apikey) | yes |
| OpenAI | `openai:gpt-6.1-terra` | [platform.openai.com](https://platform.openai.com/api-keys) | yes |
| Anthropic (Claude) | `anthropic:claude-opus-5-5` | [platform.claude.com](https://platform.claude.com/settings/keys) | no |
| OpenRouter | `openrouter:<any model>` | [openrouter.ai](https://openrouter.ai/settings/keys) | no |
| Groq | `groq:<model>` | [console.groq.com](https://console.groq.com/keys) | yes |
| Ollama (on this PC) | `ollama:<model>` | none | no |
| LM Studio (on this PC) | `lmstudio:<model>` | none | no |
| OpenAI-compatible server | `openai-compatible:<model>` plus a base URL | yours | no |

Gemini is the default because one key covers both jobs: reading the screen and
turning your speech into text.

The model must be able to read images.

Notes:

- **Voice input** works with a Gemini, OpenAI or Groq key, or with the local
  add-on (`pip install -e .[local-voice]`, runs on your PC). With Claude or a
  local model as the main model, add one of those as well. Typing works
  without any of them.
- **Claude models and declined requests.** If you pick Claude and Claude Opus
  5.5 declines a request for safety reasons, Vayke lets Anthropic's server retry it on another
  Claude model (their "server-side fallback" beta). This is on by default for
  the Claude models that support it.
- **Local models** need a large enough context window for a screenshot plus
  the list of on-screen controls. With Ollama, raise `num_ctx` if replies are
  cut off.
- You pay your provider directly. A typical request is a few screenshots and a
  short reply.

## How it works

1. Vayke takes a screenshot and reads the controls of the window in front
   through Windows UI Automation, numbering each one (`#12 button "Save"`).
2. The model answers with one plain command per line, such as `click #12`,
   `type "hello"`, `press ctrl+s`, `say "Saved."`, `done "Saved the file."`.
3. Each line runs as soon as it arrives. Vayke then looks again and repeats
   until the model says `done`, asks you a question, or you stop it.
4. Every command passes a safety gate first. Risky ones wait for your answer.

The full command list, the threads and the module boundaries are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What is and is not tested

Tested on one Windows 10 22H2 PC with two displays at different scaling:

- About 2,600 automated tests: the command parser, safety gate, key maps,
  planner loop, model providers (against recorded responses), screen capture,
  input planning, hooks, UI Automation (against a real test window), the live
  conversation (connection, audio streaming, tools, confirmations), the
  overlay and the app windows.
- **Live conversation against the real Gemini Live service,** with typed
  requests and a drawn, made-up screen (no microphone, no real screen): it
  connected in under a second, read the controls, filled a field and pressed a
  button through Vayke's own tools, held a "Send" until the user said yes, and
  answered aloud. That run cost about one cent.
- The silent practice conversation runs end to end through the real app.
- The app starts, runs the scripted practice task end to end and exits.
- **In the background, live:** the real planner loop filled a field, pressed a
  button and ticked a box in a real window through UI Automation, without
  taking focus, with a scripted stand-in for the model. A password field was
  held for confirmation and its value never reached the prompt.
- Real mouse input lands on the exact pixel asked for, Vayke's own input is
  not mistaken for yours, and the stop shortcut stays alive while input is sent.
- `--doctor` passes for screen, accessibility, stop shortcut and key storage.

Not yet verified:

- A spoken conversation on a real microphone and speakers, including
  interrupting Vayke and the echo guard on speakers.
- The liquid-glass windows and the orb on a real screen: every render so far
  was made off screen, so the live see-through glass and the animations have
  not been seen in motion.
- A full "Use my mouse" task (real clicks and typing) in real apps.
- Working in the background inside browsers, Electron apps and modern Windows apps.
- Hold-to-talk recording and Windows spoken replies on real hardware.
- The tray icon, its menu and its notifications on the real taskbar.
- Background skills on a real PC: Excel, Word and PowerPoint windows opening in
  front of you, and real changes to Wi-Fi, Bluetooth, volume and brightness.
  They were tested with stand-ins, and Office invisibly.
- Windows 11.
- Apps running as administrator, games, and remote-desktop sessions.

Bug reports with the output of `vayke --doctor` are very welcome.

## Known limits

- **Working in the background depends on the app.** It works where the app exposes its
  controls to Windows accessibility. Where it cannot press something, Vayke
  asks to use your mouse for that step.
- **Games and full-screen apps** with anti-cheat or exclusive full screen are
  out of reach.
- **Arabic spoken replies when you hold to talk or type** need an Arabic voice
  installed in Windows (Settings > Time & Language > Speech). In a live
  conversation Google's voice speaks Arabic without one.
- **Live conversations need Google.** There is no offline conversation mode;
  with a local model, use hold-to-talk or type.

## Where things are kept

| What | Where |
|---|---|
| Settings | `%APPDATA%\Vayke\settings.json` |
| Keys | Windows Credential Manager, entries starting with `Vayke:` |
| Run history and log | `%LOCALAPPDATA%\Vayke\` |

Delete those and Vayke is gone without a trace.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: [SECURITY.md](SECURITY.md).

```powershell
.venv\Scripts\pip install -e .[dev]
```

```powershell
.venv\Scripts\python -m pytest
```

## Credit and licence

Vayke's design follows [Freefall](https://github.com/walidboulanouar/freefall)
by the Freefall contributors: plain line commands that run as they stream, a
numbered table of on-screen controls, the four modes and the safety rules.
Parts of the code are adapted from it; they are listed in [NOTICE](NOTICE).
Vayke is an independent project and is not affiliated with Freefall.

MIT licence. See [LICENSE](LICENSE).
