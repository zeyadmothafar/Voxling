# Security

Vayke can see your screen and control your mouse and keyboard, so security
reports get priority over everything else.

## Reporting a problem

Please do not open a public issue for a vulnerability. Use GitHub's private
"Report a vulnerability" button on the repository's Security tab. Include what
you did, what happened, and what you expected. You will get a reply within a
few days.

Things we especially want to hear about:

- a way for content on the screen (a web page, a document, an email) to make
  Vayke do something the user did not ask for
- a way to act without the safety gate, or to get past a confirmation
- a case where Esc twice does not stop Vayke, or held keys are not released
- a password field's value being read, logged or sent
- an API key appearing in a file, a log, an error message or a process list
- another program on the PC being able to drive Vayke

## What Vayke promises

- **Esc twice stops everything**, in every mode.
- **Dangerous actions ask first**: sending, deleting, paying, entering
  credentials. An unanswered question is a "no".
- **Password fields are never read.**
- **Keys live in Windows Credential Manager** and nowhere else.
- **No telemetry.** Local preferences and history live under Windows Local
  AppData. The model in use gets the preference notes and a short index of recent
  conversations, and can look up more on request; turn this off in Settings > Privacy.
  Enabling it permits preference notes and relevant conversation excerpts
  to be sent to those models. Live audio and screen sharing still use Google.
  History screenshots are optional. Text filters cannot catch every secret,
  so keep sensitive information out of preference notes and transcripts.
- **Image generation** requires approval to send a prompt to Google or OpenAI
  and may use paid credit. Generation saves a new local PNG.
- **Administrator windows are refused**, not half-driven.

## What Vayke cannot promise

A model decides what to click. It can misread the screen or misunderstand you.
Use Dry-run to see what it would do, keep confirmations on, and do not leave
it unattended with anything you could not afford to have changed.

## Supported versions

Only the latest release gets fixes.
