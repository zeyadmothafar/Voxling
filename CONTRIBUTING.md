# Contributing to Voxling

Thanks for helping. Voxling controls people's computers, so the bar for changes
is "safe first, then useful".

## Set up

You need Windows 10 (version 2004 or later) or Windows 11, 64-bit
[Python 3.11](https://www.python.org/downloads/windows/) and
[Git](https://git-scm.com/download/win). Run these in PowerShell, one at a
time.

1. Fork the repository on GitHub, then clone your fork:

   ```powershell
   git clone https://github.com/<your-account>/Voxling.git
   ```

   ```powershell
   cd Voxling
   ```

2. Make a virtual environment:

   ```powershell
   py -3.11 -m venv .venv
   ```

3. Install Voxling with the test tools:

   ```powershell
   .venv\Scripts\python -m pip install -e ".[dev]"
   ```

4. Add app connections (the `mcp` SDK). The connection tests that need it
   skip without it, and CI installs it:

   ```powershell
   .venv\Scripts\python -m pip install -e ".[connections]"
   ```

   To test with exactly the versions CI uses (`requirements/README.md`):

   ```powershell
   .venv\Scripts\python -m pip install --require-hashes -r requirements\lock-dev.txt
   .venv\Scripts\python -m pip install --no-deps -e .
   ```

   Optional: speech-to-text on your own PC.

   ```powershell
   .venv\Scripts\python -m pip install -e ".[local-voice]"
   ```

5. Check your PC:

   ```powershell
   .venv\Scripts\voxling --doctor
   ```

Run the app from source with `.venv\Scripts\voxling`. Add `--verbose` to see
the log in the console.

## Run the tests

Draw Qt windows off screen, so tests never show a window:

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
```

Then run the whole suite:

```powershell
.venv\Scripts\python -m pytest
```

Or one file:

```powershell
.venv\Scripts\python -m pytest tests\test_instant.py
```

Some tests need parts of a real PC: real Office, a sound output device, an
interactive desktop, or the real Recycle Bin (`VOXLING_REAL_RECYCLE`). Where a
part is missing, the test skips and says why. Set `VOXLING_TESTS_NO_DESKTOP=1`
to skip the tests that show real windows or read the screen.

GitHub runs the same suite on Windows for every push to `main` and every pull
request (`.github/workflows/tests.yml`), and again before any installer is
built.

## Translations

Every sentence a user can read goes through `tr(...)` (or `N_(...)` for
module constants). The English sentence is the key. See the top of
`src/voxling/ui/i18n.py` for the details.

When you add or change user-facing text:

1. Rewrite the string list and add the new keys to every language:

   ```powershell
   .venv\Scripts\python -m voxling.ui.i18n --extract
   ```

2. Translate the new keys in `src/voxling/ui/locales/ar.json`, `es.json`,
   `fr.json` and `nl.json`. If you cannot, say so in the pull request and
   someone will help.

3. Check that nothing is missing. CI runs this and fails on any gap:

   ```powershell
   .venv\Scripts\python -m voxling.ui.i18n --check --strict
   ```

A `# tr: <note>` comment on the line of the call gives translators context,
such as "a button" or a length limit.

## How the code is organised

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) first. In short, under
`src/voxling/`:

- `core/` is pure logic with no Windows calls: the command grammar, the safety
  gate, quick commands, settings. It is the easiest place to start.
- `win/` is the Windows layer: capture, UI Automation, input, hooks.
- `brain/` is the task loop, live conversations, the screen worker and the
  model adapters.
- `skills/` are the background jobs: files, Office, system, media, web.
- `connections/` are app connections through MCP
  (see [docs/connections.md](docs/connections.md)).
- `voice/` is the microphone, speech-to-text and spoken replies.
- `ui/` is the tray, panel, settings, the orb and the translations.

## The Mac preview

Voxling for Mac is an early preview, and its code is not on `main` yet. It
lives on the [`macos/preview`](https://github.com/zeyadmothafar/Voxling/tree/macos/preview)
branch, under `src/voxling/mac/`, and its guide is `docs/macos-preview.md` on
that branch. Send Mac changes as pull requests against `macos/preview`, and say
which Mac and which macOS version you ran them on. GitHub runs the Mac tests on
Apple Silicon and Intel Macs (`.github/workflows/macos-tests.yml` there).

## Rules that keep this safe to run

1. **Tests never touch the real machine.** No real clicks or key presses, no
   microphone, no sound, no model calls, no writes to the real settings or
   registry. Use the fakes and `VOXLING_HOME`.
2. **Nothing bypasses the safety gate.** Every acting command goes through
   `SafetyGate.check`. A new way to act needs a matching rule and tests.
3. **The hook callbacks stay tiny.** Windows silently removes a slow low-level
   hook, and that hook is the kill switch.
4. **Never read, log or send a password field or an API key.**
5. **No telemetry and no new network destinations** without a setting the user
   turns on and a line in the README's "What leaves your PC".
6. **No new dependency without a reason** in the pull request. This program
   injects input; every package it loads is part of its attack surface.

## Pull requests

- One change per pull request, with tests.
- Say how you tested it, and on which Windows version. The pull request
  template lists the checks.
- If you used an AI assistant, say so, and make sure you ran the result on a
  real machine.
- User-facing text is plain and short: say what happened and what to do next.
- Add a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md) for anything a
  user would notice.

## Reporting bugs

Open an issue with the bug report form. It asks for the output of
`voxling --doctor`, your Windows version, the mode and the steps. Security
problems go through [SECURITY.md](SECURITY.md), never a public issue.

## Good first areas

- More apps and folders for `open "..."`.
- Quick commands in more languages (`src/voxling/core/instant_phrases.py`).
- Safety-gate word lists for more Windows display languages.
- UI Automation quirks of specific apps (with a note on what you observed).
