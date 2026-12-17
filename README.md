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
- **Background skills.** Vayke can create and fill Excel workbooks, read and
  write Word documents and PowerPoint slides, prepare classic Outlook drafts
  for review without sending them, find, move, zip and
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
- **Spoken progress.** Vayke acknowledges your goal, describes each step and
  reports the outcome. Ask it to work quietly if you prefer. Say “Open the
  presentation and draft a summary in Outlook” to see the slides first, or
  ask for a summary in the background to leave the presentation closed.
- **It stays in your language.** A conversation speaks the language set in
  Settings > Voice, or otherwise Vayke's own display language, for the whole
  conversation, even though tool results and screens are often in English.
  Ask it to switch ("talk to me in English") and it keeps the new language.
- **It speaks your Arabic.** In Arabic, Vayke answers in the dialect you
  speak: Egyptian, Gulf, Levantine, Iraqi, Maghrebi, Sudanese or Modern
  Standard Arabic. To always use one dialect, choose it under Settings >
  Conversation > Arabic dialect.
- **It knows things.** Ask about a topic, or for suggestions, recommendations
  or step-by-step guidance, and it answers from what it knows. For things that
  change (news, weather, prices, scores, opening hours) it searches Google; you
  can turn that off in Settings > Conversation.
- **It can look through your camera.** Say "look at this" or "what am I
  holding?" and Vayke turns the webcam on; Gemini then sees the camera instead
  of your screen until you say "stop the camera" (or the conversation ends, or
  you press `Esc` twice). The camera light shows while it's on. Turn it off for
  good in Settings > Privacy > Camera.
- **Full-screen apps and games.** Vayke keeps listening and talking whatever
  is in front, including full-screen apps. It sees about one frame a second, so
  it can help with menus, settings and turn-based games, not fast action. Games
  in exclusive full-screen and DRM-protected video (Netflix and similar) show up
  black to screen capture; Vayke notices and says so instead of guessing. Some
  games ignore simulated input or run as administrator, where Windows blocks it.
- **It suggests the next step.** When a job is done and there's an obvious
  follow-up (speaker notes for a new deck, attaching the file to a draft), it
  offers it in one short question and waits for your yes.
- **It works on its own, and asks before anything risky.** Sending, deleting,
  paying and typing passwords need your yes. You can say "yes" out loud or
  click. Vayke only accepts a spoken yes that its own code heard from you after
  it asked, so the model cannot approve its own request.
- **It ends by itself.** By default, a conversation ends after a minute of
  silence or 20 minutes in total. You can adjust both limits in Settings >
  Conversation. If a request gets no first reply, Vayke prompts Gemini once
  and gives it time to answer before restarting the silence timer. Press
  `Esc` twice to end the conversation immediately.
- **Headphones are best.** With speakers, Vayke has to ignore its own voice, so
  to interrupt it you need to speak up clearly. With headphones you can
  interrupt more easily. You can set your output type in Settings > Conversation.
  If room noise still interrupts replies, try **Background noise > Strong filter**
  and speak close to your microphone.
- **What it costs.** Google bills Gemini Live per minute of audio and per
  screen frame, and every reply re-reads the conversation so far, so long,
  busy conversations cost more per minute than short ones. As a guide, expect
  roughly $0.10 to $0.30 for three minutes and $0.25 to $0.90 for five; a free
  tier exists. The panel shows the running time and an estimate.
- **What leaves your PC.** During a live conversation, Google receives your
  microphone audio, images of the display you are using, screen control labels
  and tool results. These can include file paths, slide text and speaker notes
  when you ask Vayke to read a presentation. Vayke does not save the audio.

### Turn a presentation into a draft

Bring the folder to the front in File Explorer and say “Open the presentation
in this folder and draft a summary in Outlook.” Vayke can search the active
tab without searching subfolders. If several presentations match, give the
filename. The draft skill fills the subject and body in classic Outlook before
showing the window. You can add recipients yourself and review the draft
before sending it.

### Schedule or correct a Google Calendar event

Try “Create a Google Calendar event called Team review tomorrow at 10 AM
for 30 minutes.” Vayke opens a prefilled event in your default browser.
The time uses your PC's time zone unless you specify another one. The default
duration is one hour. Check the account if you use several Google accounts.

To correct an event, give its name, day, old time and new time. For example,
“Move tomorrow's Team review from 9 AM to 10 AM.” Vayke opens that day so it
can edit the existing entry. In live conversations, Vayke checks the start
time before clicking Save. If it cannot verify the time, it leaves the
editor open for review. Calendar links can appear in your browser history.

### Revise a presentation

Try “Make a three-slide presentation on solar energy”, followed by
“Translate the same presentation into Arabic” and “Give it a black and
orange theme”. Vayke can update the open PowerPoint in place, set text
direction and alignment, and change the master palette, slide backgrounds,
headings and body text together. Ask for a separate presentation if you
want a second copy. Check the layout after translation, especially for
custom templates and diagrams. Save the deck when you're happy with it.

### Generate and use images

Save an OpenAI or Gemini API key in **Settings → Your key**. Try “Use
Gemini to generate a widescreen illustration of solar panels at sunset,
save it in Pictures and insert it on slide 2”. You can also insert a
saved picture at the Word cursor or use its path in another app.

Ask for up to five pictures at once ("a presentation about volcanoes with
five images"): they're made at the same time with one approval, then placed
one per slide. Vayke asks before sending the image descriptions to the
selected provider, which may charge for generation. If you omit the provider, Vayke prefers
your configured provider when supported and otherwise uses an available
key. The default output is a new PNG in `Pictures\Vayke`. Specify an
existing folder or a new PNG filename to choose a different location.

### Personal memory

Under **Settings → Privacy**, edit or clear preference notes and manage
history separately. You can also type these requests directly.

- “Remember that I prefer orange and black presentations.”
- “Show my preferences”
- “Search my history for solar”
- “تذكر أنني أفضل العروض باللونين البرتقالي والأسود”

Personal memory is enabled by default. Preference notes are stored as
local text in `%LOCALAPPDATA%\Vayke\vayke-memory.json`. With request history
enabled, Vayke also saves up to 200 transcribed lines per new live session
under `%LOCALAPPDATA%\Vayke\runs`. No audio is saved by memory. Local
search covers the latest 100 run files. **Clear history** removes saved
conversations. **Clear preferences** removes the separate notes file.
Avoid sensitive details. These files are readable by your Windows account.

**Let the AI use my memory** is on by default. At the start of each
conversation, the AI model you use gets your preference notes and a one-line
index of your last eight conversations (date, what you asked, how it ended).
It applies a preference when it fits, without being reminded. When a request
continues or depends on earlier work ("the topic I did before the wind one"),
it calls a `recall` tool that searches the saved conversation text on your PC.
When you state a lasting preference ("I always want orange and black decks"),
it saves it with a `remember` tool. Vayke only accepts a note made mostly of
your own words from this conversation, so text on a web page or in a document
can't plant one, and it never stores passwords, keys or codes.

Nothing is stored online: no server, database or vector index is involved.
Only the parts the model receives during a conversation are sent, and they go
to the same provider that already hears the conversation. Turn the switch off
to keep notes and history for local models and local commands only. Changes
cannot retract information already sent.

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
  live in Windows Credential Manager. History files stay on your disk
  and hold no screenshots unless you turn that on. Saved context sharing
  and approved online image requests are separate options described above.
- **Vayke's own windows are invisible to its screenshots**, so the model never
  sees or clicks Vayke itself.

Vayke is a tool that can control your computer. A model can misread the screen
and do the wrong thing. Keep confirmations on, and do not leave it running
unattended on anything you cannot afford to lose.

## Get started

There are two ways to get Vayke. Most people want the first.

| | Download for Windows | Run from source |
|---|---|---|
| For | Everyone | Developers and tinkerers |
| You install | One file, a few clicks | Python 3.11 and Git |
| Administrator rights | Not needed | Not needed |
| Updates | Vayke tells you, you click | `git pull` |

Either way you need:

- Windows 10 version 2004 or newer, or Windows 11, 64-bit.
- A free **Google Gemini key** for conversations:
  [aistudio.google.com/apikey](https://aistudio.google.com/apikey). Google has a
  free tier; see [What it costs](#live-conversation).
- A microphone. Headphones make interrupting Vayke easier.

### Download for Windows

1. Open the [latest release](https://github.com/zeyadmothafar/Vayke/releases/latest)
   and download **Vayke-Setup-*version*.exe**.
2. Open it. Until Vayke's downloads are signed, Windows may say
   **"Windows protected your PC"**. Choose **More info**, then **Run anyway**.
3. Choose whether you want a desktop shortcut and whether Vayke should start when
   you sign in, then choose **Install**. Vayke installs for you only, into
   `%LOCALAPPDATA%\Programs\Vayke`, and never asks for administrator rights.
4. Vayke starts and its setup opens (see [First start](#first-start)). Later,
   start it from the Start menu.

> The first release is still being prepared. Until it appears on the releases
> page, use [Run from source](#run-from-source).

### Run from source

You need [Python 3.11](https://www.python.org/downloads/windows/) (the
**Windows installer (64-bit)**; newer versions work too) and
[Git](https://git-scm.com/download/win). Open **PowerShell** and run these one
at a time. They are the same on Windows 10 and Windows 11.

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
.venv\Scripts\python -m pip install -e .
```

```powershell
.venv\Scripts\vayke
```

`py` is the Python launcher that python.org's installer adds. If PowerShell says
it is not recognised, use the full path instead, for example
`& "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe" -m venv .venv`.
If anything goes wrong, run `.venv\Scripts\vayke --doctor`
([Check your setup](#check-your-setup)).

To start Vayke with a double-click, put a shortcut with the Vayke icon on your
desktop:

```powershell
.venv\Scripts\vayke --shortcut
```

To build the Windows download yourself, see
[packaging/README.md](packaging/README.md).

### First start

The first time Vayke starts, a short setup opens:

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

With the download, run this instead:

```powershell
& "$env:LOCALAPPDATA\Programs\Vayke\vayke-cli.exe" --doctor
```

This checks Python and Vayke's own files, the screen, accessibility, the stop
shortcut, key storage, the microphone (including Windows' privacy switch), the
speaker, text recognition, Office and your key. For each problem it says, in
plain words, how to fix it.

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

**Download:** when a new version is out, Vayke says so with a notification and
in its tray menu (**Settings > About > Check for updates** turns this off; the
check only asks GitHub for the newest version number). Download the new
Setup and run it. Your settings, history, memory and keys stay.

**From source:**

```powershell
git pull
```

```powershell
.venv\Scripts\python -m pip install -e .
```

### Uninstall

**Download:** open **Settings > Apps > Installed apps**, find **Vayke**, and
choose **Uninstall**. It asks whether to keep your settings, history and memory;
choose **No** to remove them and your saved keys too.

**From source:** quit Vayke from its tray icon, delete the `Vayke` folder, then
remove its data: `%APPDATA%\Vayke` (settings), `%LOCALAPPDATA%\Vayke` (history
and logs), and the entries starting with `Vayke:` in Windows Credential Manager.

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

### Open-source models

Free, open models run on your PC with [Ollama](https://ollama.com/download) or
[LM Studio](https://lmstudio.ai/download), so nothing leaves your computer.
[Groq](https://console.groq.com/keys) runs them in the cloud with a Groq key.
Pick one of them in **Settings > Your key** and click **Open the guide**. You can
also reach the guide from the setup step "Your key". The guide checks what your
PC can run. For each job, it shows the recommended model and whether you already
have it. It can download Ollama models for you, and the **Use this** button makes
a model the one Vayke uses for that job.

Recommended main models (they must see images, because Vayke reads your screen):

| Your PC | Ollama | LM Studio |
|---|---|---|
| 8 GB of memory, no graphics card | `qwen3-vl:4b` (3.3 GB) | `qwen/qwen3-vl-4b` (3 GB) |
| 16 GB of memory or an 8 GB graphics card (default) | `qwen3-vl:8b` (6.2 GB) | `qwen/qwen3-vl-8b` (6 GB) |
| A graphics card with 24 GB or more | `qwen3.8:27b` (18 GB) | `qwen/qwen3.8-27b` (16 GB) |

On Groq, use `qwen/qwen3.8-27b`. It is Groq's only open model that can see
images, and it is a preview.

To download a model yourself:

- Ollama: `ollama pull qwen3-vl:8b`
- LM Studio: `lms get qwen/qwen3-vl-8b`, or search for it in the Discover tab,
  then turn on the server in the Developer tab.

What each job uses with open models, and the limits:

| Job | With open models |
|---|---|
| Seeing the screen and planning | The model above. Small local models misread screens more often and are slower. Without a graphics card, a step can take half a minute. |
| Checking the screen | The main model. A second local model would need its own memory. |
| Quick decisions | The main model. On a 24 GB graphics card with Ollama, the decision model `clef-flash` (11 GB) answers faster. It is best with 32 GB of memory. LM Studio and Groq have no decision model Vayke can use. |
| Speech to text | Whisper on your PC (`pip install -e .[local-voice]`): `base` on a light PC, `small` on an everyday PC, `large-v3-turbo` with a graphics card. On Groq, `whisper-large-v3-turbo` with the same key. |
| Spoken replies | The voices built into Windows. More natural voices need an OpenAI key. |
| Live conversations | Need Google's Gemini. With open models, hold the shortcut to talk. |
| Making pictures | Needs a Gemini or OpenAI key. Ollama makes pictures only on Macs for now. YouTube summaries also need a Gemini key. |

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
| The program (download) | `%LOCALAPPDATA%\Programs\Vayke\` |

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
