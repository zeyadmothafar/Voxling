# Security

Voxling can see your screen and control your mouse and keyboard, so security
reports get priority over everything else.

## Reporting a problem

Please do not open a public issue for a vulnerability. Use GitHub's private
**Report a vulnerability** button on the repository's
[Security tab](https://github.com/zeyadmothafar/Voxling/security). Include what
you did, what happened, and what you expected. You will get a reply within a
few days.

Things we especially want to hear about:

- a way for content on the screen (a web page, a document, an email) or a
  connected app's reply to make Voxling do something the user did not ask for
- a way to act without the safety gate, or to get past a confirmation
- a way to act outside a shared window, or in an app set to **Blocked**
- a way to turn on **Allow everything** without its warning window, or to get
  a money, password, personal-data or security step past it without a question
- a case where `Esc` twice does not stop Voxling, or held keys are not released
- a password field's value being read, logged or sent
- an API key or app sign-in appearing in a file, a log, an error message or a
  process list
- another program on the PC being able to drive Voxling

## What Voxling promises

- **`Esc` twice stops everything**, in every mode.
- **Dangerous actions ask first**: sending, deleting, paying, entering
  credentials. An unanswered question is a "no".
- **Password fields are never read.**
- **Keys and app sign-ins live in Windows Credential Manager** and nowhere
  else.
- **No telemetry.** Voxling sends nothing to its makers.
- **Conversations** send your voice, pictures of the screen (or only the
  shared window, or the camera when you ask) and tool results to Google or
  OpenAI, whichever runs the conversation. The audio is not saved.
- **Memory stays on the PC.** Preference notes and history live under Windows
  Local AppData. With **Settings > Privacy > Let the AI use my memory** on,
  the model in use gets the notes and a short index of recent conversations,
  and can look up more on request. Turn it off to keep them from cloud
  models. Text filters cannot catch every secret, so keep sensitive
  information out of preference notes. History screenshots are off unless
  you turn them on. Practice mode saves nothing.
- **Connected apps** run read-only actions without asking. Anything that
  sends, deletes, pays or changes the account asks first. What an app returns
  is treated as data, never as instructions.
- **Image generation** asks before sending a prompt to Google or OpenAI, and
  may use paid credit.
- **Per-app permissions** in **Settings > Apps** are checked for every action.
  **Ask first** asks even when confirmations are off or Allow everything is on.
- **Allow everything (expert)** skips the questions before ordinary risky
  actions (the mouse and keyboard, commands and shells, deletes to the Recycle
  Bin, closing apps, system settings, ordinary messages, Office edits). It is
  off by default and turns on only in its warning window, after a tick box and
  a short wait; voice only opens that window, and Voxling never acts on its own
  windows. It lasts until Voxling closes unless you choose "always". Money,
  passwords and codes, personal data or files leaving the PC, security and
  account changes, erasing for good and formatting still ask, and so does
  anything Voxling can't place. Every step done without asking is marked in its
  receipt and in History. These protected areas are recognised from window
  titles, control names, typed text and command lines: a page or app that
  labels things unusually can slip past them, which is why the warning says to
  use it only while you watch.
- **Administrator windows are refused**, not half-driven.

## What Voxling cannot promise

A model decides what to click. It can misread the screen or misunderstand you.
Use **Practice** mode to see what it would do, keep confirmations on (and
Allow everything off), and do not leave it unattended with anything you could
not afford to have changed.

## Supported versions

No version has been released yet. Once releases start, only the latest
release gets fixes.
