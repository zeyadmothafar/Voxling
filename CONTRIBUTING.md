# Contributing to Vayke

Thanks for helping. Vayke controls people's computers, so the bar for changes
is "safe first, then useful".

## Set up

You need Windows 10 (version 2004 or later) or Windows 11, and Python 3.11+.

```powershell
git clone <your fork>
cd vayke
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe -m vayke --doctor
```

Run the app from source with `.venv\Scripts\python.exe -m vayke`. Add
`--verbose` to see the log in the console.

## How the code is organised

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) first. In short:

- `core/` is pure logic with no Windows calls: the command grammar, the safety
  gate, instant commands. It is the easiest place to start.
- `win/` is the Windows layer: capture, UI Automation, input, hooks.
- `brain/` is the task loop, the executor and the model adapters.
- `voice/` is the microphone, speech-to-text and spoken replies.
- `ui/` is the tray, panel, windows and the on-screen companion.

## Rules that keep this safe to run

1. **Tests never touch the real machine.** No real clicks or key presses, no
   microphone, no sound, no model calls, no writes to the real settings or
   registry. Use the fakes and `VAYKE_HOME`.
2. **Nothing bypasses the safety gate.** Every acting command goes through
   `SafetyGate.check`. A new way to act needs a matching rule and tests.
3. **The hook callbacks stay tiny.** Windows silently removes a slow low-level
   hook, and that hook is the kill switch.
4. **Never read, log or send a password field or an API key.**
5. **No telemetry and no new network destinations** without a setting the user
   turns on and a line in the README's "What leaves your computer".
6. **No new dependency without a reason** in the pull request. This program
   injects input; every package it loads is part of its attack surface.

## Pull requests

- One change per pull request, with tests.
- Say how you tested it, and on which Windows version.
- If you used an AI assistant, say so, and make sure you ran the result on a
  real machine.
- User-facing text is plain and short: say what happened and what to do next.

## Good first areas

- More apps and folders for `open "..."`.
- Instant commands in other languages.
- Safety-gate word lists for more Windows display languages.
- UI Automation quirks of specific apps (with a note on what you observed).
