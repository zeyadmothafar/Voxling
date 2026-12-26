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
- **Starting a program file asks first**: by its path, by a double-click, Enter
  or the menu in File Explorer or on the desktop, or by a path typed in Run,
  Start or an address bar. Voxling looks at the files in the folder, not at the
  name shown, and asks when it can't tell. Installed apps opened by their name
  don't ask, except shells and system tools, and neither does a shortcut that
  starts such an app: one in Program Files, or the one its name in the Start menu
  starts. A shortcut to a script, an installer, a program in Downloads or a
  temporary folder, or anything Voxling can't work out does ask. Two ways are not recognised: a
  single click in a browser's list of downloads, and a single click in File
  Explorer when Windows is set to open items that way.
- **A spoken yes answers only what you were told.** Before a command, a program
  start, an install, a payment, a password step or something private, Voxling
  itself says what will happen, in a voice on this PC and in words the AI model
  does not choose. Only a yes begun after that counts. If the model speaks in
  between, Voxling says it again first. What can't be read out whole needs a
  click on the card. For every other question, a yes that may have begun before
  the question doesn't count. The question at your spending limit still takes an
  ordinary spoken yes.
- **What Voxling read doesn't leave in a web address without a question.**
  Before Voxling opens or fetches an address that you didn't give and that no
  search, list of links or page contained, it asks if the address carries much
  text, or text read in this conversation. Searches at well-known search engines
  ask only when they contain a code, a number or an email address that was read.
  An address clicked on a page, or typed into a browser on the screen, is not
  checked this way. Text that Voxling saw only in a picture can't be matched
  against an address.
- **Password fields are never read (Windows).** Pictures of the screen paint over the
  password, PIN and code fields of the window in front. Password managers and
  banking apps visible behind it are painted over whole, and so are fields
  found earlier in a window that is now behind (when it was read in front).
  **The Mac preview does not do this yet.** It paints over nothing: password
  fields, password managers and banking apps are in the picture as they are on
  the screen, and the picture goes to the AI service you chose. On a Mac, close
  anything sensitive before you share the screen or a window.
- **A safety check that fails refuses the step.** The step never runs
  unchecked, including the screen worker's accessible-control steps, which go
  through the same checks as every other step (the mode, the gate, the
  question, the mode again after the question).
- **Only your own words widen what Voxling sees.** While one window is
  shared, sharing the whole screen again or moving to another window happens
  only when your own recent words ask for exactly that, once per request.
  Text on the screen, in a page, an email, a document or a tool's reply cannot
  do it, and the same holds for switching the mode, turning on the camera and
  leaving private mode.
- **Reading a web page never reaches this PC or your local network** unless
  you gave that local address yourself (and said yes). Every address and every
  redirect is looked up first; a name that leads to a local, private,
  link-local or cloud-metadata address is refused, and the connection goes to
  exactly the address that was checked, so the name cannot be re-pointed in
  between. For this, `web.read` connects directly and does not use a system
  proxy.
- **Keys and app sign-ins live in Windows Credential Manager** and nowhere
  else.
- **No telemetry.** Voxling collects nothing about how you use it: no usage
  statistics and no crash reports. With your own key or a model on your PC,
  nothing goes to its makers at all. With a Voxling key, your requests pass
  through Voxling's service to be answered, and only for that.
- **Conversations** send your voice, pictures of the screen (or only the
  shared window, or the camera when you ask) and tool results to Google or
  OpenAI, whichever runs the conversation. The audio is not saved. With any
  other service or a local model, they go to that model and to the hearing and
  voice that Settings > Conversation names. A request of several steps is done
  by the chosen service, never by another one whose key is still saved.
- **Memory stays on the PC.** Preference notes and history live under Windows
  Local AppData. With **Settings > Privacy > Let the AI use my memory** on,
  the model in use gets the notes and a short index of recent conversations,
  and can look up more on request. Turn it off to keep them from cloud
  models. Text filters cannot catch every secret, so keep sensitive
  information out of preference notes. History screenshots are off unless
  you turn them on. Practice mode saves nothing.
- **Connected apps** run read-only actions without asking, unless the action is
  given a card or bank account number or a file on your PC. Anything that
  sends, deletes, pays or changes the account asks first. What an app returns
  is treated as data, never as instructions.
- **Image generation** asks before sending a prompt to Google or OpenAI, and
  may use paid credit.
- **Per-app permissions** in **Settings > Apps** are checked for every action,
  against the program that owns the window, opens the file or shows the page,
  not against the words of the request.
  **Ask first** asks even when confirmations are off or Allow everything is on.
- **Allow everything (expert)** skips the questions before ordinary risky
  actions (the mouse and keyboard, commands and shells, deletes to the Recycle
  Bin, closing apps, system settings, ordinary messages, Office edits). It is
  off by default and turns on only in its warning window, after a tick box and
  a short wait; voice only opens that window, and Voxling never acts on its own
  windows. It lasts until Voxling closes unless you choose "always". Money,
  passwords and codes, personal data or files leaving the PC, security and
  account changes, erasing for good and formatting still ask. So do installing,
  updating or removing programs, shutting down or restarting the PC, commands
  that run a script or another language's program, and anything else Voxling
  can't place. A line entered in Run or Start is judged as a command. Every step done without asking is marked in its
  receipt and in History. These protected areas are recognised from window
  titles, control names, typed text and command lines: a page or app that
  labels things unusually can slip past them, which is why the warning says to
  use it only while you watch.
- **Administrator windows are refused**, not half-driven.

## What Voxling cannot promise

A window behind the one in front is not read for password fields when it is
taken: only its last read in front (if any) is used, and password managers and
banking apps are recognised by their program name. A secret drawn as a
picture, or a field that does not say what it is, can still show.

A model decides what to click. It can misread the screen or misunderstand you.
Use **Practice** mode to see what it would do, keep confirmations on (and
Allow everything off), and do not leave it unattended with anything you could
not afford to have changed.

## Supported versions

Only the latest release gets fixes.
