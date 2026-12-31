# Changelog

All notable changes to Voxling (called Vayke up to 0.4.0, and Amrak before that)
are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and Voxling uses
[semantic versioning](https://semver.org/). Older sections keep the name the app
had then.

Version 0.6.0 is the first public release. Versions 0.4.0 and 0.5.0 to 0.5.4 had
draft releases only.

## [Unreleased]

### Changed

- On a web page the on-screen worker is now given the page's own structure with every
  look: how far down the page is, how many links, buttons and fields it has, and its
  things by name and kind, also those that are scrolled out of view, what the job names
  first. Before, it had the picture and a short list of what was in view.
- A control of a web page that the on-screen worker chose is scrolled into view in one
  step, checked for anything lying over it, and pressed with one real click; text goes
  into a field of a page by a real click and the keyboard, and is read back. A scroll in a
  browser moves the page in one step by its own position instead of wheel steps.
- On a web page the on-screen worker asks before a press that may pay, send, delete, sign
  in, accept terms, download or send a form, also where neither the model nor the older
  word list wanted a question, and before a press that changes the page unless you named
  it. It never types into a field for a password, a code or a card number. No check it
  had was taken away.
- Screen jobs on web pages, faster: a job that names a button, a link or a box of the
  page is chosen by the quick model also when that control is far down the page, and
  where the page itself shows what the press did (another address, a ticked box, new
  buttons), no second model has to look at the pictures before Voxling says it is
  done. Running a site's own search is no longer asked about as "send this form?".
  Fixed: text typed over a search box "In the background" could stand there twice.
- After a second independent review of those changes: on a web page Voxling adds a
  question only where a button's own words name a risk (paying, sending, deleting, an
  account, consent, a download). It no longer asks before a video's Play, a tick box, a
  filter's "Apply", "Clear all" over a set of choices, "Add to basket" or a menu item,
  which the released version never asked about. The safety check now judges the very
  control that is pressed, also on a page that moved after Voxling looked at it. Enter or
  Space on a button is judged like a click on it. A press never lands on something
  inside a link, also when it has the link's own name, and a control that is gone is
  never pressed again by its name alone. More card fields are known as fields Voxling
  never types into, and more keys count as typing there.
- A job that is one press of a button or link the request names ("switch to the Talk
  tab") is finished the moment the page shows what the press did, without a model being
  asked whether anything is left. The quick step now waits a second longer for its
  answer before the slower screen model takes over: on a slow connection two in eleven
  answers came just too late.
- "Search this site for ..." is done in one go: the words go into the site's own search
  box once, are read back, are sent, and Voxling says it is done when the page's address
  shows the results. No question is asked for it. (Built, and switched off in this
  release: see the next point but one.)
- After a third review of the work on web pages: a request of two parts ("open the menu,
  choose NL", "search this site for teapots, open the first result") is no longer called
  done after its first part, and "done" after one press is said only when the pressed
  button, tab or link itself shows it. A banner that slides over a button while Voxling
  waits for your answer no longer takes the click. Voxling stops asking before everyday
  presses on web pages (a link to the basket, the contact page or the sign-in page, Save,
  Update, Share, Reply, Clear all, a cookie notice's button); it still asks before paying,
  deleting, sending a filled form, accepting terms and downloading. A house-number box
  named "Number" can be typed into again, and more keys count as typing in a card field.
- Two shortcuts on web pages are built but switched off in this release: ending a
  one-press request ("open the main menu", "switch to the Talk tab") right after the press
  without asking a model, and doing "search this site for ..." without a model. Both told
  from the words of the request that nothing more was asked, and a fourth review showed
  that this cannot be told from a list of words: "Click File Open" and "Search this site
  for teapots sorted by price" were called done after the first step. Whether a request is
  finished is the decision model's call again, as it already is for "go to the next page".
  Also from that review: Insert counts as typing in a card field; a link to another page
  is not asked about because its name speaks of downloading ("Download center", "Get the
  app"); Enter in an empty form, or beside a helper button, adds no question.
- After an independent review of those changes: a button of the same name in every row
  is never mixed up after a scroll (a control is found again by its own place, never by
  its number); a click on a card that is one link cannot land on a button inside it; a
  harmless button is no longer asked about as "may send the form" because of a sort
  list or a filter elsewhere on the page; a page that moved is pressed where the control
  is now, where it used to be refused as covered; the added question is asked whichever
  way a press is made, and never stands in for a stronger one; nothing goes into a card
  or code field key by key or by a paste.
- A real measure for the on-screen worker on web pages
  (`scripts/real_checks/web_screen_jobs.py`: eight ordinary jobs, each with seconds,
  steps, model calls, questions and cost, done as the worker saw it and as the page
  shows it). `web.press` and `web.type` stay switched off.
- Pressing and typing on a web page by the page's structure (`web.press`, `web.type`)
  stay switched off, and that route is parked: pressing and typing on web pages is the
  on-screen worker's. What was changed before it was parked: a control of a page is
  pressed by one action of its own, chosen by what it is, and never by a second one
  when the first fails; a change is also seen in what the control says of itself (open
  or closed); a typed value is given a moment to show before it is read back; every
  stop says in one word where it stopped; and a button asks because of what the page
  holds only when the press could send it (not for choices in an unrelated panel, still
  for anything in the same form or part, and wherever the browser cannot tell).
- The real-browser check on GitHub can switch pressing and typing on for its own run
  only, reads what kind of control each one is before it presses anything (`probe`),
  and its result explains a failure by itself, in counts and kinds, with no text of a
  page.

### Fixed

- Scrolling a web page with the wheel (used only where the page gives no scroll
  position and keys do nothing) no longer turns the wheel over a map, a picture, a
  field, a slider, a list or a frame, where it would change that thing and not scroll
  the page. It picks a free point of the page, and uses no wheel when there is none.

## [0.6.9] - 2026-12-30

### Added

- **Fast scrolling on any web page, by the page's structure.** A new skill, `web.scroll`,
  scrolls the page in front in one checked step, without a picture of it: down or up a
  little, half or a screen; to the top, the bottom or the middle; to the part that holds
  some words; on through a list that loads more; inside a panel that scrolls by itself.
  It uses the page's own scroll position however far it goes, instead of many small
  steps by picture, checks what changed and says what is in view next. It is understood
  in English, Arabic, Spanish, French and Dutch, on left-to-right and right-to-left
  pages. Measured in a real Chrome on a long encyclopedia article: one screen down in
  0.69 s, to the bottom in 0.73 s, back to the top in 0.58 s, each checked by the page's
  own position.
- A check of scrolling in a real Chrome runs on GitHub
  (`.github/workflows/real-web-check.yml`, by hand or by pushing to a `checks/...`
  branch).

### Changed

- Pressing a button and typing into a field of a web page by the page's structure
  (`web.press`, `web.type`) are written but **not switched on** in this version: on a
  real page a press was not seen to change anything and a site search was not typed.
  Until they are proven there, a button or a field on a page is worked on the screen as
  before, with the questions that has. The rule they will follow ("navigating and reading
  run at once; anything that changes something asks") is in `docs/always-allow.md` under
  "Not switched on yet".

### Fixed

- "Scroll to the History part" at the top of a long article answered "already in view"
  and moved nothing when the contents list beside the article holds the same word (seen
  on the first real run). The part is now where its heading itself stands.

### Security

- The "press" action of `web.pick`, released in 0.6.8, pressed a button, tab or menu item
  by a short word list of its own, with no question and on any page (a checkout page
  included). `web.pick` now presses nothing: such a step goes to the on-screen worker,
  which asks first where it has to.
- `web.pick` no longer opens a link whose address itself does something (signs out,
  deletes, buys again, starts a download).
- A tab of the page itself (a "Reviews" tab) is no longer taken for a tab of the browser
  when Voxling reads tabs, lists links, picks a page or looks for the YouTube tab.
- No scroll key or wheel step is sent while a Ctrl, Shift, Alt or Windows key is held
  down (it would be read as another action).
- A question that could not be worded is still asked, in the app's own voice, and cannot
  be allowed for good.

## [0.6.8] - 2026-12-30

### Added

- **"Always allow" for steps that are not sensitive.** When Voxling asks before making
  images or before watching and summarizing a video, you can press **Always allow** on
  the question. You can also answer "yes, always" (also in Arabic, Spanish, French and
  Dutch): Voxling then asks once, in its own voice, whether to stop asking, and a yes to
  that gives the permission. From then on that kind of step runs without asking. Settings
  > Safety lists what it does without asking; each one can be taken back, or all at once.
  It still asks past 8 images or 3 videos in one request, past 16 images in ten minutes
  or 24 in an hour, when a subscriber's allowance is nearly used up or cannot be checked,
  and in private mode. Sending, deleting, paying, settings, passwords, programs and
  anything in your apps always ask, and "always" changes nothing about how an answer to
  them is understood. A yes covers what its question named: when a job needs several
  images, the first question says how many, and the yes covers exactly that number. The
  receipt and History say when a step ran on your permission, also when it failed.
  Voxling's own question about the permission takes only a plain yes, begun after all of
  it was said, or the button on its card. Where an image or video question offers no
  "Always allow" (private mode, an unusually large request, an allowance that is nearly
  used or unknown), "yes, always" is a yes for this once, and Voxling says why it asked.
  "Allow everything" and its warnings are unchanged. See `docs/always-allow.md`.

### Fixed

- **People you saved are found by the name you say.** A meeting "with Sara and Ahmed",
  asked for in Arabic, asked for both email addresses although both were saved in
  Settings > People: the names were saved in Latin letters and said in Arabic ones. A
  saved person is now found across both scripts and the usual spellings of a name (سارة,
  Sara, Sarah; Ahmed, Ahmad, أحمد), for calendar events in Google Calendar, Outlook and
  Teams and for email drafts ("email Sara"). Two saved people who both fit are asked
  about by name, a name that is not saved is asked about by that name, and an address is
  never guessed.

- **Presentation pictures with the text inside them.** Ask for slides where "the picture
  takes the whole slide and the text is part of the picture", in English, Arabic,
  Spanish, French or Dutch, and that is what you get: each picture covers its slide and
  carries that slide's title and points, drawn into the picture by Voxling itself so every
  word is spelled as written, Arabic joined and right to left. Before, the text was put in
  text boxes over the picture. You can also ask for a full picture behind the slide's
  text, or a picture beside it; without a word about it, nothing changes. Pictures made
  only for the slides are saved in Voxling's folder without the question where to save
  them, and five pictures are now made at the same time instead of two by two.

- **Things on a web page are picked by the page itself, never by a click on a picture.** "Open the first video", "the
  third result", "the latest one", "the one about the budget", "the next page" and "search this site" now go through
  one new skill, `web.pick`, which reads the page's own links, labels and menus. Adverts and sponsored results, shorts,
  channels and playlists are passed over when a video was asked for, and the browser's own tabs can no longer be hit.
  A YouTube search opens the video itself in one step, "latest" goes by the date the site gives (and says it), and
  the tab is read back after opening. A video summary takes the video that was just opened, checks first that the
  video is public, and says what to do when the service is busy. A news story that cannot be read is replaced by the
  next one, and Voxling says which.

## [0.6.7] - 2026-12-28

### Changed

- **The Windows download is signed.** `Voxling.exe`, `voxling-cli.exe`, the installer and
  the uninstaller carry a signature that names IDEALYZE LLC as the publisher, so Windows no
  longer says "Unknown publisher" and can tell if a file was changed. Windows may still
  show its blue "Windows protected your PC" notice for a new version until enough people
  have downloaded it. Nothing else in the app changed since 0.6.6.

## [0.6.6] - 2026-12-27

### Changed

- **On-screen jobs need fewer steps.** When Voxling works in an app by looking and
  clicking, and you name something that is further down a page or a long list, it
  now finds it at once and scrolls straight to it. Before, it scrolled, looked and
  thought again, up to its limit.
- **Long Settings pages take one or two steps.** In Windows Settings and store
  apps a scroll moved the page only a little and nothing further down was found
  by name, so Voxling scrolled again and again. It now goes straight there.
- **A sum on the calculator is quick.** For a job like "work out 58 times 12"
  Voxling presses all the keys at once instead of thinking about each one, and
  tells you the result it reads there.
- **Voxling knows more of the buttons in a crowded window.** It was told of 40 at
  most, so the "=" of the Windows Calculator was missing. It is now told of 80.

### Fixed

- **"The top six news articles on Yahoo News" goes to Yahoo News.** Voxling looked
  for stories on whatever page the browser showed, found none, and stopped. It now
  reads the site you name, and opens it when it has to. If you name none and the
  page in front has no news, Voxling asks once which site you want, and where to
  save in the same question.
- **Drawings in Paint come out as asked the first time.** Three circles could have
  lines across them and still be called done. Voxling now looks at Paint's canvas when
  it has drawn, draws it again if it is not right, and checks the number and colours
  you asked for.
- **A folder that opened is said to be open.** Voxling opened it and then said it
  could not verify it. It now looks at which folder File Explorer shows. And when it
  says it could not verify something and finds out later that it worked, it tells you.
- **An older Teams event is not taken for the new one.** When the calendar shows an event
  of the same name at another time, Voxling moves it only if it surely was not there
  before. Otherwise it tells you both times and leaves the event alone.
- **Half a sentence no longer starts a job.** When only the first half of a request had arrived, Voxling began with it and then
  asked for everything again. It now waits for the rest.
- **Voxling says so when your plan stops a job.** When the allowance was used up or
  the plan was not active in the middle of a job, you could hear that a document
  could not be saved or a result could not be checked. You now hear and read the
  real reason, what was made and what is missing.
- **Voxling can check its on-screen work with a Voxling key again.** Its second look
  at the screen got no answer, so finished jobs ended with "could not verify".
  save in the same question. If it does not know the site you name, it says so
  and asks for the address.
- **A slow app is no longer pressed twice.** When a window took a second or two to
  answer a press, Voxling took the press for one that did nothing and pressed
  again, which could make two of something. It now waits up to two seconds first.
- **A finished job is no longer called unfinished.** The check at the end could
  look at a picture of the window from before the app was done. It now always
  looks at the window as it is.
- **A button that moved is found again.** When a page changed while Voxling was
  thinking, a click could land on the button's old place. Voxling now checks, and
  finds the button again when there is only one of that name.
- **Clicks reach drawn areas,** such as a time line or a menu that an app paints
  itself. Voxling's first press there did nothing and it gave up.
- **One busy moment of Google's service no longer ends an on-screen job.** Voxling
  asks once more after a second. With a Voxling key it still asks only once.
- **Web pages scroll as far as asked.** In Chrome, Edge and similar browsers a
  scroll could move the page much less than Voxling meant.
- **The download carries every licence it should.** Settings > About > Open-source
  notices now shows the LGPL and GPL that Qt is under, and the licences of Python
  and all packages in the download, with their exact versions. It also says where
  Qt's source code is and how to run Voxling with your own copy of Qt. Sound files
  the app never used, some with Steinberg's ASIO code, are no longer installed.
### Added

- **The Windows download is ready to be signed.** Once signing is switched on, the
  installer, the uninstaller and Voxling itself carry the publisher's name, and a
  release stops if any signature is missing or wrong. It is off for now, so the
  download is still unsigned.

## [0.6.5] - 2026-12-27

### Fixed

- **"A short summary of each in a new Word document" makes one document.** Voxling
  took it for a separate document for each story, refused to put them together,
  and ended without a document. One name for the file ("save it as Tech news")
  also means one document now. "A document for each", "each in its own document"
  and "six documents" still make one each.
- **Several pictures at once work with a new Voxling plan.** Asking for a slide
  deck with five pictures could make one and stop with "Voxling got too many
  requests at once". With a Voxling key, pictures now take turns, and Voxling
  waits and tries again by itself when your other work keeps it busy. A deck with
  several pictures can take a minute or two longer. When there isn't enough of
  your allowance left for a picture, Voxling says so, and no longer that you have
  used all of it.
- **A folder you name inside another is the folder used.** "In my Documents,
  Voxling demo folder" was read as two places. When something else of the same
  request was saved first, such as the pictures for a presentation, everything
  went to Documents. It is now one place, for every kind of file, and a folder
  that is not there is asked about.
- **The closing sentence says where a file really is.** It could name the folder
  that was asked for while the file was somewhere else. It is now compared with
  where the file was saved, and says so plainly when the two differ.
- **Voxling no longer goes through your own browser tabs to read the pages it
  opened.** Reading the pages of a job brought your other open tabs to the front,
  one after another, and sent the text of those that were not mail, calendar, bank
  or password sites to the AI model with the rest. Voxling now visits and reads only
  the tabs it opened for the job. It reads yours when you ask for them ("summarise
  my open tabs"), and "this page" is only the tab in front. A tab that no longer
  shows the page Voxling opened is left alone, and it says so.

## [0.6.4] - 2026-12-27

### Added

- **A cancelled plan says when it ends.** Settings > Your key and your plan's
  page now show the day and time a cancelled plan ends, that it won't renew, and
  that your key works until then. Before, they still said when the allowance
  resets, so you could not see that cancelling had worked. If you change your
  mind and keep the plan, they show the reset date again.

## [0.6.3] - 2026-12-26

### Added

- **Voxling says what you can use in the first days of a new plan.** In those
  days a part of the month's allowance is available, and the rest opens after
  them. Settings > Your key and your plan's page show how much you can use for
  now, and the day and time the rest opens, on your PC's clock. If you use that
  part up, the panel and the conversation say so in plain words.

### Changed

- **Asking an AI app about a file asks you first.** ChatGPT (Codex), Claude, Grok
  Build and Antigravity can read files on your PC and send what they read to their
  own online service. Voxling now asks before a question that names a file or
  folder, and before a question to an app you did not ask for by name, also with
  Allow everything on. A ready-made app whose arguments or folder you changed asks
  each time.
- **More actions of connected apps ask first.** An action counts as reading only
  when its own name says so: `run_query`, `mark_read` or `search_and_replace` now
  ask, and one that finds or shows passwords, keys or tokens is refused. The
  question shows the action's real name beside the title the app gave it.

### Fixed

- **Allow everything keeps its promises for connected apps.** Paying, deleting,
  changing access, and sending card numbers or files ask on every way to an
  action, and so does the first yes to a program a connection starts. A card
  number or a file asks whatever the action is for: adding a page or uploading
  as much as sending a message. An action that only reads asks for them too, also
  with Allow everything off.
- **A connected app comes back after your PC was offline.** Voxling goes on trying
  every few minutes, and asking for something in that app connects it at once.
  Before, only Settings or a restart brought it back.
- **Longer jobs no longer send every action of every connected app to the AI
  model,** which cost money on each job.
- **Connected apps work in typed commands and workflows,** also Grok Build and
  other names with a hyphen, and a step can wait for one of the AI apps.
- **Reading from a connected app is no longer reported as unconfirmed.**
- **An older Claude or Cursor command-line app never runs with looser limits.** It
  runs without the option it does not know, or Voxling says to update it.
- **Smaller fixes for connections:** quotes around a server's arguments are
  understood; a sign-in that cannot be saved no longer removes the one that works;
  one page or action you may not use no longer asks you to sign in again; another
  page can no longer end a sign-in under way; more kinds of hidden text are
  removed from what apps send.

- **A job of several steps stays with the service you chose.** In a conversation,
  a request such as "count the PDFs in Downloads and put the number in a note"
  goes to a second model that plans and does the steps. That model is Google's,
  and it was used whenever a Gemini key was saved, also when you had since chosen
  Ollama, LM Studio, OpenAI, Claude, Groq, OpenRouter or your own server: the
  request, window and button names, file text the steps read and your preference
  notes went to Google. Now it is used only with Gemini as your service, or with a
  Voxling key. With any other service, your own model does the whole job, and
  Settings > Conversation no longer shows the choices for the second model.
- **The app says where your screen and voice really go.** With one of Ollama's
  online models, or with Ollama or LM Studio on another computer, Settings and the
  panel said that your screen and voice stay on this PC. They now say that the
  screen goes to Ollama's servers or to the other computer, and "nothing leaves
  your computer" is no longer shown beside such a model. The sentence also follows
  what hears you in a conversation, which can differ from what hears you when you
  hold to talk, and names the service that reads the answers aloud.
- **A conversation with a model on your PC keeps your memory.** With "Let the AI
  use my memory" off, your notes and history stay away from online models only.
  A conversation with Ollama or LM Studio on your PC was treated as online and got
  neither; it now has both, as typed requests always did.
- **"On this PC only" also guards the connection to Claude**, as it already did
  for every other service.
- **"On this PC only" covers reading and opening web pages, installs, online
  commands and connected apps.** Only web search was refused before. Now reading a
  page or its links from its address, opening one in the browser, opening a new
  event in Google Calendar, installing or updating a program, and commands that ask
  another computer (ping, nslookup, downloads) are refused too, and connected apps
  are neither checked nor reconnected until the private conversation ends. Pages
  already open in your browser can still be read from the browser, and addresses on
  this PC still work.
- **Settings > Apps holds for apps that are not named.** With Slack set to
  Blocked, "close Slack" was refused, but closing the window in front, or a window
  given by its number or title, was not. Voxling now finds the window, shortcut,
  file or browser first and goes by the program it belongs to. A blocked or
  "Ask first" browser also counts for opening pages, reading tabs and links, and
  web emails; a file counts as the program that opens it; and an Outlook draft
  follows Outlook's own setting. If another app comes to the front while Voxling is
  asking you, nothing is done in it. The list of open windows leaves hidden apps
  out and gives only the name of blocked ones.
- **A spending limit no longer stops a conversation that costs nothing.** With
  today's or this month's limit used up, a conversation with Ollama or LM Studio
  was refused, though typed requests to the same model went on and the notice said
  that models on this PC still work. It now starts, and is not ended at the limit.
  A conversation that hears you or answers through a paid service still counts.
- **Steps in a conversation are counted at their real cost.** With Groq,
  OpenRouter and paid OpenAI-compatible servers, an answer that used a tool was
  written into Settings > Spending as free, because Voxling stopped reading it before
  the service said what it cost. It now reads on, unsaid, for up to a second.
- **Voxling no longer reads code aloud.** A model that forgot the marks around a
  tool call had the call read to you as "name, look, args". An answer that starts
  like that is held until it is clear what it is.
- **Models that think before they answer have room to do so in LM Studio and on
  compatible servers.** A short answer was limited to a few words, thoughts
  included, so such a model could run out before it wrote anything. Thoughts whose
  opening mark is missing are no longer taken for the answer either.
- **Clicks land right with Qwen3-VL through OpenRouter**, which counts positions on
  the screen its own way.
- **The doctor accepts a server without a key**, and Claude with a key from the
  environment.
- **"Read my open tabs" leaves out more private pages.** Gmail was skipped unless
  you named it; Yahoo, Proton, iCloud and other mail sites, banks, payment sites and
  password managers now are too.
- **Voxling itself asks aloud before the riskiest steps.** In a conversation,
  before a command, an install, a payment, a password or something private,
  Voxling now says in a few words what will happen ("Permission needed: Run
  ipconfig. Shall I?"), in a Windows voice of this PC. Your spoken yes counts only after that. When the text is too long
  to read out, or the PC has no voice for it, press Allow on the card. A no
  counts at any time.
- **Allow everything still asks before installing or removing programs and
  before shutting down or restarting the PC,** and its warning says so. The same
  goes for opening an installer such as `setup.exe`.

### Security

- **Starting a program from File Explorer asks first.** A double-click, Enter,
  Open in the menu, or a path typed or pasted in Explorer, Run or Start asks when
  it would start a program or script, or when Voxling can't tell. It looks at the
  file itself, since Explorer hides extensions. Folders, documents and shortcuts
  to installed apps open as before.
- **A yes counts only when Voxling knows you said it after the question.** If it
  can't tell, it asks once more.
- **A web address that would carry away what Voxling read asks first,** unless
  you gave the address, or a search, a list of links or a page did.
- **Reading back a copied password asks first.** This covers a copy made with an
  app's Copy button or Ctrl+C when the button, field or window names a password,
  code, key or vault, or the text has a key in it.
- **The name of a button or window can't pose as an instruction.** Line breaks in
  names are removed before the AI model sees them.
- **The question card ignores a click in its first half second,** so a click
  already on its way can't press Allow. Not now works at once.
- **Mentioning the background or the camera no longer switches to it.** You have
  to ask for the switch.
- **Allow everything asks about more commands:** a command line entered in Run or
  Start, reading key and sign-in folders, uploads, Python and other scripts, and
  other ways of erasing for good.
- **Smaller ones:** a program name that is really an option never reaches winget;
  dropping something on an app set to Ask first asks; and the quiet command
  setting asks before reading the registry's environment values and the command
  lines of running programs.

## [0.6.2] - 2026-12-26

### Added

- **Hold-to-talk works with an OpenRouter key.** Until now only a conversation
  could hear you through OpenRouter. With OpenRouter as your service, holding
  the shortcut to talk now uses the same key and the same Whisper model. With
  another service, a saved OpenRouter key is used when no OpenAI, Groq or Gemini
  key is saved, before Whisper on your PC. You can also pick it in Settings >
  Voice > Speech to text.

### Fixed

- **The README says what hears you with each service.** Its table said "Voice
  input: no" for Claude and local models, as if voice did not work with them. It
  does: another saved key or Whisper on your PC turns your speech into text. The
  README and the open models guide now also say that the installed app does not
  include Whisper.

### Changed

- **The open-source notices are part of the installed app.** Settings > About has
  "Open-source notices", which shows Voxling's licence and the licences of the
  open-source work in it, inside Voxling. The Windows installer now puts both files,
  `LICENSE` and `NOTICE`, on the PC; it left them out before.

## [0.6.1] - 2026-12-26

### Fixed

- **Move an event that is already in Teams.** "Move my Budget review to 8 pm",
  "move it to Monday at 3" and "make it an hour long" open the day and time
  in the event's own form, change them, and look at the calendar afterwards.
  "Changed" is said only when the calendar shows the new day and time. When
  other people are in the event, Voxling asks before Teams tells them, on the screen and
  aloud, also when everything is allowed. Events that end after midnight work
  too. Seen in the real Teams app on 26 December: the time, the day and the length
  of a test event without guests. An event with other people in it has not been tried there.

## [0.6.0] - 2026-12-26

### Added

- **Add a guest to an event that is already in Teams.** "Add Sara to the Budget
  review event in my Teams calendar": Voxling finds the event, shows the same
  guest card, puts each approved address in the event's own form, and asks once
  more before it is sent, on the screen and aloud, naming the guests and saying
  that people already in it may be told too. That question comes even when everything is allowed; one yes
  covers that event and those guests for ten minutes. "Added" is said only when
  the event was opened again and lists them. A no shuts the form with nothing
  saved, a repeating event or two of one name are asked about first, and no
  mouse click is ever sent. Seen to work in the real Teams up to the Send button, which no check may press: the first real Send will show what Teams asks after it.
- **A Voxling key: one key for everything.** Subscribe, get a key by email,
  paste it, and Voxling works, with no Google or OpenAI account of your own.
  "Voxling key" is the first choice in Settings > Your key and in the first
  setup. Voxling checks the key before it saves it, and shows your plan, how
  much of this month's allowance is used, the day it starts again, and a button
  to manage the subscription (the link comes by email). When the allowance is used up, the plan is off or
  the key is wrong, it says so in plain words. It never uses another key
  instead. Your own key keeps working exactly as before. Voxling keeps the key
  to itself: it sends it to no other service or address, hides it from what the
  assistant reads, types it nowhere, and runs no command that reads your saved
  passwords, also when everything is allowed. In a conversation with a Voxling
  key it answers from what it knows and offers to open a web search for what
  changes, such as news and prices; Settings says so. No request that may
  have counted in your month is sent a second time by itself. Voxling's service is
  not online yet, so there are no Voxling keys to buy so far.
- **Invite people by name.** "Create an event called Budget review on Friday
  at 7 pm and invite Sara and omar at example dot com": Voxling takes an
  address you gave as it is, looks a name up in your own people list
  (Settings > People: add, change, remove, or paste several lines at once),
  then in Google Calendar's own suggestions, and otherwise asks you. It never
  makes an address up, and a name that fits two people is never taken
  silently. Before anything with a guest is saved you get one card with the
  event and every guest: the name you said, the whole address, where it comes
  from, and whether an invitation is emailed. You can type or paste an address
  on the card for a guest who is unknown or wrong, without starting again. The
  card comes even when everything is allowed, and it does not take the
  keyboard from the app Voxling is working in. After saving, the event is read
  again and its guests are compared with what you approved; a difference is
  told plainly. The same list and the same card come before a meeting in
  Outlook or Teams, where you still press Send yourself. The people list stays
  on this PC. Guests are invited only when you press Yes on the card: nothing
  you say or type approves it. Spoken approval of guests is off, by decision,
  after four reviews each found a way for words that were no yes to everyone
  to invite all of them. When you say yes, the card stays, nothing is saved,
  and Voxling tells you once to press Yes on the card. A plain no takes the
  card away, and so does anything that asks for a change ("just Sara", "that
  one", another day or time, another person): Voxling goes on with what you
  said and shows a new card. Whatever else you say while you look for the
  card ("ok I will", "one second", "I pressed it") leaves it up, and "where
  is it?" gets one sentence that says where the card is. Enter in an address
  box on the card is no longer a yes: only the button is, and it invites
  what the card held when you pressed it. While an address is missing,
  Voxling tells you to type it first. A new event's form is read before it
  is saved: when the calendar has put another address in a guest's place, it
  is not saved and nobody is invited. Taking a guest out still needs no
  card, since no invitation goes: Voxling now tells you exactly who was
  taken out, by the whole address. The event that is saved is the one the
  card showed: its day and time are worked out once, when you ask, and not
  again when you press Yes (a card left up for a minute, or over midnight,
  used to save a later minute or day). On the pages of Google Calendar,
  Outlook and Teams, which Voxling tells by the page's address or by the
  event's form in the app, a job on the screen does not type, paste, drag or
  pick a guest in the guests field, and does not type through several fields
  with one text that holds a Tab: it is sent to the calendar step and its
  card instead. Voxling does not open a calendar link that carries guests.
  This holds under any setting, and it is the direct route only. For every
  other way a guest may have got onto such a page, Voxling asks before it
  saves or sends: when the page shows a guest that no card of yours covered,
  or the button is a Send, you get a question that names the guests and says
  that saving can email them. It is asked even when everything is allowed,
  and one yes covers that page and those guests, the calendar's own "Send?"
  after it too. Google Calendar in Gmail's side panel and an event's form of
  Outlook on the web under a mail address count as such pages now. Ordinary
  work on those pages (a description of several lines, a start time, any
  key, saving an event without guests) is not held up, and on a page Voxling
  cannot tell for sure the rule does nothing. While a card is up, a line
  about the card itself ("it doesn't work", "not yet", "will it email
  them?", "I just pressed it") leaves it up, and "call it lunch" or "I
  changed my mind" takes it away as any change does. A new
  guest for an event that is already in Outlook is not added for now:
  Voxling says so. Whatever starts the step (a request by voice, a job in
  the background, a workflow, Allow everything), the same card comes, and
  without the press of its button nothing with a guest is saved. What you
  typed on the card is kept for the next card of the same event, unless you
  said that it was wrong. The Yes button invites exactly what the card shows
  and its question names. An address
  counts as yours only when you said or typed it; one that came from
  anywhere else is offered on the card for you to choose, never taken, and
  never picks between two people of one name. The history of a job no longer
  keeps a guest's address beyond what you said yourself. A single word that is
  not someone's first name ("Omar" for Sara Omar) is offered, not taken. The
  card's "Yes" can be pressed a moment after it comes up, so a click meant
  for the app underneath approves nothing. Tried on stand-in pages; in the
  real Google Calendar only the look-up of a made-up name was tried, and
  nothing with a guest was saved there.
- **Summaries in Word documents, and the email after them, take seconds.** "Open
  the top six news articles, summarise each into its own Word document, then
  email them" took 47 seconds for the documents and 19 more before the email
  opened. Now the six documents take about 6 seconds, and the email opens at
  once. The summaries of news stories and web pages are written by the fast
  model of your own AI service, all at the same time, and your main model is
  asked only for one that did not come. Spreadsheets and attached files are
  still summarised by your main model, which does that better. Several Word
  files are written directly, without starting Word; they look the same, and
  open in Word only when you ask to see them. One document alone opens in Word,
  as before. The email uses the summaries already written instead of reading
  the documents back. And Voxling asks for the news site and the place to save
  in one question; when only the place is missing, it already reads and
  summarises while you answer, and stops that at once if you say stop or ask
  for something else.
- **Guests, place and description of a Google Calendar event by asking.** "Add
  name at example dot com to the dummy event" now adds the guest on the event's
  own page in a few seconds, instead of clicking through the screen for a
  minute. An address you say aloud is written out ("at", "dot", "underscore",
  "dash", in all five languages) and read back to you. When Voxling is not sure
  of it, it asks you once to spell or type it, and it never guesses. Before a
  guest is added, Voxling asks you once, with every address in the question,
  also when everything is allowed: the event goes on that person's calendar.
  The question says whether an invitation is emailed; say "without sending an
  invitation" and none goes. Taking a guest out, setting the place or the
  description, and "open the event" work the same way. To take a guest out,
  only that guest's own Remove is pressed: the button on their line that
  names them, never one beside it that takes something else off the event.
  When a press leaves the guest listed, Voxling tries that same button once
  more and then the Enter key on it; if the guest is still there, nothing is
  saved and Voxling tells you that the event's page is open. Words said before a spoken
  address ("please add bob at example dot com") are never written into it:
  Voxling asks you to spell it. A guest is told by the
  whole address, and only that address on the event's page counts as added. A
  description of several lines is typed line by line, and the typing ends when
  the focus has left its box. In Teams and Outlook the event is still moved or
  renamed by Voxling, which says that place and description (and, in Outlook,
  guests) are not done there yet; no screen job is ever told to press Send.

- **The caption follows the voice.** Voxling's words now appear above the orb one
  by one as you hear them, instead of a sentence at a time. They stop when the
  voice pauses or you talk over it, words already there stay where they are,
  and Arabic grows from the right. The panel and screen readers still get whole
  sentences.

- **See which Voxling is running.** Started from the code, Voxling says "Test
  version" and its commit in the tray icon's tooltip and in Settings, so it is
  not mistaken for the installed one.
- **Clicking through an app is about twice as fast.** On the screen, a small
  fast model now takes the plain steps ("Notifications", that switch, "Apply")
  when it is sure of them, and the bigger model takes the rest. Deleting an
  event in the calendar takes about 10 seconds instead of 25. Deleting,
  sending, paying and signing in ask you exactly as before, and nothing is
  called done before it is checked. It needs a Gemini key; without one, screen
  jobs work as they did.

- **The same for Google Calendar.** Deleting, moving and renaming an event now
  works directly in Google Calendar in Chrome, Edge or Brave, in seconds
  instead of a click at a time. When it is not open, Voxling opens it on the
  right day and says so. Other people in the event get no email unless you ask
  for it.
- **Delete, move or rename a calendar event by asking.** "Delete the dummy
  event today at 10 pm" finds it in Teams or Outlook, asks you once, removes it
  and looks at the calendar again before saying it is gone. For a repeating
  event it asks whether you mean this one or all of them, and it tells you
  first when other people would get a cancellation.
- **One question for one action on the screen.** Your yes to a deletion now also
  answers the app's own "are you sure?" and a second try. Anything else still
  asks. Screen jobs also back out of a text box they opened by accident, go on
  properly after you say "continue", and are faster.

- **Voxling only does what you asked for, and asks when you want a say.** A
  question gets an answer, never a job left over from an earlier conversation.
  Say "suggest a website and then open the top six stories" and Voxling offers
  two or three, waits for your choice, then does the whole request without
  asking again for anything you already said. This works for any job, not only
  the news. "Open the news" with no site named asks once which one you want,
  unless a news page is already in front or your preferences name one. Say "you
  pick" and it picks.

- **A damaged file no longer resets Voxling.** Your settings, workflows,
  personal memory and connections each have a copy beside them. When a file is
  damaged (a power cut, a full disk) Voxling restores it from the copy, keeps
  the damaged one, and tells you once. If there is no copy, your settings start
  again but blocked apps, private mode and spending limits are kept where they
  can still be read, and Voxling says what to check. A file another program is
  using is waited for and never written over. Deleting a memory or your data
  deletes the copies too.

- **Voxling finds your event on the calendar itself.** After saving a Teams
  event it goes to the calendar, to the event's day and time, and shows it to
  you before saying it is there. "Go to the calendar and verify" does the same
  for Teams and Outlook, only looks, and says "not there" only after reading
  that whole day. When a check sees only part of a window, Voxling now knows
  there is more below.
- **Voxling never says "done" before it is checked.** While a job runs, or when
  a step couldn't be checked, Voxling holds its voice for about a second until
  it knows what it is about to say, so a "done" that nothing verified is never
  heard; it tells you what was done and what it couldn't check instead (Settings
  > Conversation, on). Follow-ups such as "make those longer", "email that file"
  or "move that event" work on what the last job made, never on a search of
  your folders; a second request while a job runs joins it. Settings >
  Conversation > Planning model: Gemini 4 Hydrogen, or Gemini 4 Neon, more
  accurate and about twice the price a job.

- **Rewrite Word documents you already have.** "The summaries are too short,
  make them more detailed" now rewrites the body of one Word document or many
  in one step (all of it, one section or one paragraph), keeping each title and
  the text's look, then saves and checks them; "Undo that" puts them back.
  Voxling also reads the text of Word, Excel and PowerPoint files when asked to
  read a file. It only touches documents you named or it made in this
  conversation; for any other it asks first.
- **Calendar events in one step.** "Create an event tomorrow at 4 pm called
  X" now opens a filled new event in the calendar in front, or the one you
  name: a Teams meeting form, an Outlook event, or Outlook on the web and
  Google Calendar in your browser. Voxling works out the day and time from your
  own words (in any of its languages) and says them back exactly. It never
  clicks through the calendar and never sends an invitation without your yes.
- **Requests of several steps go to a stronger model.** The voice now hands any
  request of two or more steps to your typed-request model, which plans and
  runs every step with the same questions and checks and then gives one
  result; each real step shows beside the orb as it starts, and a job that
  stops to ask where to save goes on from there after your answer. On a
  20-task bench it got 20 right with no wrong "done", against 16 with 2 wrong
  "done" before. Settings > Conversation > "Hand multi-step jobs to a worker"
  turns it off; "Say the job's real steps" (off) also has the voice say each
  step, and it never describes a step that has not happened.

- **Summaries without the stall.** "Summarise each of these six news stories
  into its own Word document" and "put a summary of this file in the email
  body" now finish in one step: Voxling reads the pages or the files and writes
  the summaries with your text model, in your language, then makes the
  documents or the draft. Before, the voice conversation sometimes stopped right
  at that step. Each summary shows on the spending meter.
- **Web searches give their results.** A search now lists its top results
  (title and address) from the results page, and "open the Wikipedia page for
  X" or "open the official site of Y" opens the right page in one step. Voxling
  can also read one section of a page ("the section about its fall") and
  scroll the browser there when you ask.
- **A job that stops halfway is told its next step.** When Voxling stops after
  one step of a longer request (a search done, the page not opened; a workbook
  saved, no email yet), its reminder now names the next step, such as "call
  web.mail_with_files with Book1.xlsx attached", instead of a plain "you are
  not finished". A quick model works it out only when this happens (about
  0.7 s and a tenth of a cent). If Voxling says nothing at all, it gets one
  stronger nudge, and then you are told what was done and what is left; it
  never says the job is done. A step that already worked is never named again.
  Settings > Conversation > "Keep stalled jobs moving" turns it off.
- **Scrolling and reading costs fewer replies.** When Voxling scrolls a window
  in a conversation, what is now on screen comes back with the step, so it no
  longer has to look again before reading it. On the cost bench a "scroll this
  list and find the cheapest" request went from 7 live replies to 3. Settings >
  Conversation > "Show the screen after scrolling" turns it off.
- **Cheaper model for jobs (test, off).** Settings > Conversation: the live
  voice only talks, and every job on the PC runs on a cheaper text model, with
  the same safety questions, receipts and checks. It is off because the cheap
  model was not yet as accurate as the live voice on the cost bench.
- **"Open the six news at the top of this page, each in its own tab, and put
  each summary in its own Word document."** Voxling now reads the links a page
  really has, in the order you see them (top to bottom, left to right), keeps
  only the news stories (no menus, sign-in, comments, videos or adverts, one
  link per story), opens exactly those as tabs, reads them and makes one
  document each. It never makes up an article's address, says by headline which
  stories it could not read, and if you asked for six and fewer were made, it
  says how many are missing instead of "done".
- **Talk over Voxling at a normal voice.** With speakers, Voxling now removes
  its own voice from what the microphone hears (echo cancellation, WebRTC's,
  on this PC) instead of only waiting for you to be louder than it. It stops
  talking about 0.2 s after you start, and the start of your sentence is no
  longer cut off; it also no longer stops itself on its own voice. With
  headphones it is not needed and stays off. Settings > Conversation > Echo
  cancellation turns it off. New there too: Voice detection, Standard or
  Smart (a small speech model on this PC that tells voices from fans and
  typing, so a noisy room does not keep Voxling waiting).
- **Voxling sees full-screen games and video players.** The screen is now
  copied the way Windows' own compositor shows it (DXGI Desktop Duplication, or
  Windows Graphics Capture on Windows 11, where its yellow border can be
  hidden), so DirectX games, flip-model and full-screen windows no longer come
  out black; a whole-display copy takes a few milliseconds instead of ~50. The
  old copy stays as the fallback, and Settings > General > Screen capture can
  pick one. DRM-protected video (Netflix and the like) stays black, as Windows
  blanks it for every app. Small real changes (a typed word) now count as a
  change for the live picture, a blinking caret or the clock still don't, and
  the screen worker reacts sooner after each step.

- **Voxling gives the mouse back.** When a step needs the real mouse, Voxling
  borrows the pointer only for that burst of steps, then puts it back exactly
  where it was and brings your window back to the front (unless you asked to
  see the other one). A small orange "Voxling is using the mouse" pill sits by
  the pointer meanwhile. Buttons, ticks, tabs and lists are pressed through
  accessibility first, even in "Use my mouse", so the pointer moves less. If
  you touch the mouse or keyboard while Voxling uses them, it pauses and says
  so once; say "continue" when you're ready. Settings > Safety > Taking over:
  "Give the mouse back after each step" and "Pause when I touch the mouse"
  (always on with Allow everything).
- **"Summarise these 5 articles, each in its own document."** Voxling reads
  several web pages in one go (by address, or the tabs you have open), keeps
  only the article text, and makes one Word document per article, each saved
  under its title where you choose (asked once) and checked. Asking again or
  saying "continue" makes only the documents still missing. No more select-all
  and copy, and reading back what Voxling itself copied no longer asks you.
- **"Install VLC", "set up Grok Build".** Voxling installs, updates and
  removes programs with winget, the Windows Package Manager: it finds the
  program, shows you its name and publisher once, installs it silently and
  checks it is there. The official install commands of Grok Build, Claude
  Code, Codex, Antigravity, uv and a few others can run too, after you see
  the exact command and the site it downloads from. Any other command that
  downloads and runs a program is still refused, with winget offered instead.
- **"Set up Grok Build" is finished, not just offered.** After installing an
  AI app, Voxling offers to set up its connection and does it: turns it on
  with your yes, opens its sign-in, waits, then asks it a test question. It
  connects online apps the same way, and can open any page of its own
  Settings.

### Security

- Text in a page, an email, a document or a connected app can no longer get
  Voxling to share more of your screen: only your own words widen a shared
  window. Reading a web page never reaches this PC or your home network
  through a name that points there, a password manager or banking app behind
  the window in front is blacked out of screen pictures, and a step whose
  safety check fails is not done.

### Fixed

- **An empty sum no longer breaks a conversation.** When a step found a number
  that is none, such as the average of an empty column, the message about it
  could not be read, and the conversation could end. It is now sent as empty.
- **A job ends when its result is seen, also when the internet drops.** "Open
  a video and make it full screen" was done, and then Voxling looked frozen:
  the connection was gone for 20 seconds, and the last check of the job waited
  for an answer without a limit. Now the last check takes seconds at most, a
  check nobody answers is told as "could not be checked" (never as done, and
  nothing is pressed a second time), and the orb says "Reconnecting" as soon as
  nothing goes out. A picture of the screen or a window's controls that Windows
  never gives cannot hold up a job, the conversation or the rest of Voxling.
- **Emailing a new file that was never saved works in one go.** "Take this
  file, attach it to a new Gmail email and put a summary in it", with a new
  workbook, document or presentation that is only open: Voxling saves it first.
  When you did not say where, it asks at once, before it writes anything, and
  your answer finishes the email. A place you chose earlier in the conversation
  is used again. The summary is written once, also when the email has to be
  tried again. An older file of the same name is no longer attached in place of
  the open one. The email's text no longer stays out when Gmail shows its body
  late, and attaching starts with the press Gmail has answered before: at
  most about 4 seconds of waiting before the mouse is used, not 12.
- **Teams events are made in the Teams you are looking at.** With the Teams
  calendar open in a browser tab, "on my Teams calendar" opened the form in the
  Teams app behind it, or a new tab that ended on a Teams landing page. Voxling
  now uses the Teams in front. In a browser tab it presses the calendar's own
  "New event", fills the form in, saves it and finds the event on its day, with
  no new tab. "In the Teams app" and "on the web" still decide when you say so.
  A page that is only about Teams does not count, and Outlook is as it was.
- **You hear how a Teams event ended in about 25 seconds.** It could take a
  minute: Voxling looked at the calendar five times in the same way, and a check
  right after looked again. Now a look that fails is not repeated and says why,
  a check right after uses what was just seen, and a Teams window that is still
  loading is no longer taken for "no Save button" or "the form closed". After
  pressing Save, Voxling always waits to see the form close. When it stays open
  you hear that it is not known whether it saved, and the event is never made a
  second time.
- **A Teams form that is slow to read is still read, and its Save is found.**
  A first check against the real Teams showed two things the test pages did not
  have. In the Teams app the form could not be read at all, because the window
  was too big to read in the time allowed. And in a browser the form read right,
  but no button called Save was found, and Voxling gave up at once. Now a window
  like that is read from its page instead, Save is also found when it is a menu
  item, has a shortcut after its name or shows a moment after the fields, and
  Voxling looks for it for a few seconds. The Calendar button is no longer
  pressed while a new event's form is open. Not yet confirmed on the real Teams.
- **Voxling opens the Teams calendar when its button ignores a press.** A second
  check against the real Teams made the event, and then the Calendar button
  took Voxling's press four times and nothing happened, so the event could not
  be confirmed. Voxling now says the calendar opened only after reading one,
  and when it does not open you hear once that the Calendar view did not open.
  (For a while on this branch Voxling clicked the button inside the Teams
  window; it no longer clicks anything there, see "Voxling sends no clicks into
  Teams" below.)
- **A saved Teams event is confirmed, and "+2 more" no longer stops Voxling
  from saying whether an event is there.** In a third check against the real
  Teams the event was made, found and deleted, and Voxling still said that it
  could not confirm the save and could not tell whether the event was gone.
  The new event did not show on its week for seven seconds, and the calendar
  has a "+N more" somewhere in every week. Now Voxling turns to the next week
  and back once while it waits, and looks at the day once more before it gives
  up. A "+N more" that is proven not to hide the event (above the hours, under
  another day) is left out of it. When events of that day may be folded away,
  Voxling opens the Day view, which shows them all, before it says "not there".
  Not yet confirmed on the real Teams.
- **Voxling answers about an event only from the day you asked about.** An
  independent review of the Teams calendar work found four ways it could go
  wrong, before any of them was seen in the real Teams. One was the click that
  Voxling then sent into the Teams window for a button that ignores a press
  (it sends none now, see below). Voxling presses nothing and changes no view
  while a question or a form is open. An event behind "+1 more" could be
  called "not on the calendar" when another meeting followed straight after
  it: now Voxling opens the Day view,
  or says that it does not know. "It is gone" after Delete waits its moment
  also on a day that has a "+N more". And after turning to the next week and
  back, Voxling makes sure the calendar shows your day before it answers, and
  brings it back when it does not. It also puts the calendar back into the
  view it had (the week, say), unless the Day view is what shows your event,
  and tells you in a few words when the view stays changed. Not yet tried on
  the real Teams.
- **Voxling sends no clicks into Teams.** For a button that ignored a press,
  Voxling used to send a mouse click into the Teams window. Three independent
  reviews each found a way for such a click to land on something else, and the
  third found one that can not be closed: a layer the page hides from screen
  readers got every such click in real browsers. So this is a decision, not a
  repair: Voxling no longer sends any mouse click into Teams or into a browser
  for the calendar, anywhere. It opens the Teams app's Calendar with Teams' own
  link, and presses the Calendar button, next and previous and the calendar's
  views only by the action the button itself offers. Where that does not open
  the calendar, Voxling says that it could not open the Calendar view without
  clicking; a new event is then reported as saved but not seen there, never as
  failed. Not yet tried on the real Teams.
- **Teams left on a chat no longer stops every calendar look.** With Teams on a chat or a channel, Voxling said
  "a question is open there" and opened no calendar: a poll's Yes and No, or a meeting's Join beside Close, were
  taken for a question by their names. A question now holds a look only when it lies over the page: its two
  answers stand beside each other, cover something the page listed before them, and are not inside a message,
  a list or a tree of the page.
- **A deletion answers the question, not a notice beside it.** Of everything new on the page that looks like a
  question (a notice with OK and Close, a message's preview beside Dismiss, the event page's own Delete and
  Close), the one answered is the pair whose answer is a button that says Delete, under words about deleting,
  listed last. Before, a notice's OK was pressed and the question was never answered.
- **Opening Teams' Calendar: nothing is pressed that is not the button, or twice.** Another button that lies on
  the Calendar button ("Unpin") is no longer pressed as if it were the button. A button that took its Toggle
  and says it is on is given its time to show the calendar and is asked nothing more; one that is on already
  is not toggled off. A menu of a dozen items now counts as a change of the window on a large page too, so
  nothing more is pressed behind it.
- **A deletion reads the app's question before it answers.** After you said yes to deleting one plain event,
  Voxling answered yes to whatever the calendar app asked next. Now it reads the question first. If it says that
  other people will be told (a cancellation, a notification, an email; in the five languages), or the event's
  own page shows other people in it, nothing is pressed that tells them: Voxling keeps the event and asks you its
  own question, which says so. If it asks only whether to tell them, the answer is no, and Voxling looks at the
  calendar before it says what happened. A question about the whole series is kept and you are asked "this one
  or all". A question that is not about deleting this event ("Discard changes?", one that names another event),
  and a second question after the first, are left for you. On stand-ins only: the real-app check may not make an
  event with guests.
- **Teams' Calendar from another view, without a click.** With Teams on its
  Chat or Calls view a new event was saved and then "could not be seen on the
  calendar": Teams' Calendar button answered a press and did nothing. In real
  browsers a button that stays pressed takes its Toggle and ignores a press, so
  Voxling now asks the Calendar button for each of its own actions (press,
  Toggle, Select, Expand), does the same for the box around the button, and
  gives a Teams that was handed its Calendar link more time to draw its
  calendar. Still no mouse click and no key is sent. In the real Teams app the
  button's Toggle opens the Calendar in about a second, so it is asked for
  before Teams' link, which opened nothing there.
- **Deleting a Teams event answers Teams' question once.** Teams asks "Delete
  event?" and Voxling pressed its Delete, then one more thing called Delete on
  the page behind it, which Teams answered with an error, so a deletion that
  had worked counted as doubtful. The answer is now the button beside the
  question's own Cancel, and nothing else of that name is pressed after it.
- **Voxling presses nothing in the calendar while something is open over it.**
  One press of the look went past that rule and reached the Calendar button
  behind an open dialog. Every press now goes through the same gate, which also
  holds for anything Windows itself calls a dialog and for a message with its
  buttons, in any language, or an open list that lies over the calendar's
  events or its toolbar. (A first version of this held for the real Teams
  calendar with nothing open, so nothing could be made there; a menu, a list
  or a notice that is part of the page itself no longer counts.)
  The Calendar button must be a button in Teams' own bar: a channel tab called
  Calendar or a "Next week" button on a card is never pressed. When Teams shows
  a message after Voxling asked for its calendar, Voxling says so and stops.
- **A look at the Teams calendar ends within its time and leaves the calendar
  as it found it.** The same review timed the looks with real waits: the first
  look after Save, which has 9 seconds, took up to 14.5, and making an event
  took 26 seconds where 25 is the limit. On a calendar that was slow to move,
  one look pressed "next week" ten times and left the calendar two weeks away
  without a word. A look now reads nothing that would not be read in time,
  keeps back the seconds it needs to put the view back, presses
  nothing on top of a press that has not shown yet, and gives a calendar that
  does not answer two presses and no more. Afterwards the calendar is on the
  day you asked about or where it was, in the view it had; when it is not,
  Voxling tells you where it is. A view you chose yourself while Voxling was
  looking is left alone, and a Day view that Voxling opened for an event it
  found is put back after you delete that event. Not yet tried on the real
  Teams.
- **"Is it there?" is no longer answered with yesterday's event.** When a
  calendar names the new days at once and draws their events a moment later,
  Voxling could read the event of the day before under the new day's heading
  and say that it is there. An event that stood at that very place before the
  calendar moved now has to still be there half a second later.
- **A new Teams event that shows on another day is told.** The first check of
  Teams in a real browser pressed Save, saw the form close, did not see the
  event on its day and said only that it could not be confirmed, while the
  week had an event of exactly that name. Voxling now says on which day and at
  what time the calendar shows one, and moves it to its day when it is sure
  that it is the new one. Why the real Teams showed it elsewhere, or whether
  Voxling misread its day, is not known yet; the next check writes it down.
- **Events hidden above the hours are told apart in Brave too.** In Brave the
  proof that a "+1 more" stands above the hours of the day failed by a few
  pixels, so a day with an all-day event more read as "may be hidden" where
  Chrome and Edge said "not there".
- **Deleting a Teams event takes fewer steps.** A fourth check against the real
  Teams made an event, confirmed it and deleted it. The deletion took almost
  11 seconds: Voxling pressed the event three times where once is enough,
  waited more than a second for a Delete in a menu that has none, and pressed
  the word "Delete" once more after Teams had already taken the answer. All
  three are gone, which should take about four seconds off; that has not been
  timed on the real Teams yet. A new event was not on the Teams calendar for
  about ten seconds, and it is not known yet whether it comes by itself or
  only when the week is shown again. Voxling now notes, second by second, when
  it first sees the event, so the next check can tell, and when it looks at
  the day once more it waits for the event instead of reading once. The check
  can also read the Teams calendar without making or pressing anything, to
  find out why its weeks read as if they hid events.
- **"Open the calendar on Friday", "show me that day."** Voxling brings Teams,
  Outlook on the web or Google Calendar to that day in a few seconds.
- **Less waiting before and after a job.** When you ask for something that one
  skill makes (an event, an email with its files, documents from articles), the
  work now starts as soon as Voxling has understood you: in trials about 0.3
  seconds after your last word, where it used to wait 2 to 3 seconds for its
  planning model to name a step your words had already named. You hear the result
  within about a second of the work being done, instead of 2 to 3 seconds later.
  It ends that quickly only when the result was read back and Voxling's decision
  model agrees that it is everything you asked for; otherwise the planning model
  reads the result first, as before. Jobs of several steps lose the wait at
  their end in the same way. The window in front is now read while you speak,
  so a job waits half a second at most for it.
- **Fewer jobs fail on a bad moment of the network.** A planning request that
  fails before Google answers (the network changed, or Google was busy) is asked
  once more. One that Google does not start to answer within 4 seconds is sent
  a second time, at most once in a job and about once in ten requests, and only
  on the standard planning model. When the planning model cannot be reached
  after a step has run, you are still told what that step made.
- **A dropped connection comes back in 2 to 3 seconds.** On 24 December it took
  18: Voxling kept asking Google for the old session, which Google refused four
  times. Now a new session that carries the conversation is ready beside the old
  one and is used as soon as Google refuses, or after a second of waiting. What
  you say while the connection is away is kept (up to 10 seconds) and heard when
  it is back. A "yes" said in that time never answers a question Voxling asked
  meanwhile, since you could not hear it: Voxling asks you again. A job that
  keeps running meanwhile is not started a second time, and one that ended
  meanwhile is told once and no longer also called unfinished.
- **Reading text from the screen recovers by itself.** Two slow answers from
  Windows, or one at start-up, used to switch it off until Voxling was started
  again. Now it works again as soon as Windows answers. Reading a window's
  controls is tried again when Windows refuses it at start-up.
- **Forms on the screen: typed once, taken, and many times faster.** In an app
  without a skill, Voxling typed a guest's address into the box again and again
  and it never became a guest, until you stopped it after a minute or more. Now
  it types, waits a moment for the page, picks the suggestion that is the typed
  text (or presses Enter then, not before), and looks at what the box holds.
  The same text is not typed into the same box again, and the same steps are
  not done a third time: Voxling goes another way or stops and says what is in
  the way. A whole form is filled from one look. On test pages, adding a guest
  took 14 seconds instead of 94 and failing, and a new event 16 seconds instead
  of 158 and failing.
- **"Press Enter?" says what for, and is left out in a form's own boxes.** In
  Teams every Enter after typing was asked about with the bare words "Press
  Enter", also in the calendar's event form. The question now says what would
  happen: "Send the message to …", or "Press Enter on …" where Voxling cannot
  tell what Enter does. It is left out only where the keyboard is in a box
  that is surely harmless: a search box, a recipients line, a subject, and a
  calendar form's title, place, time and attendees. Everywhere else in a chat
  or mail app it is asked as before, and an Enter that only picked a name no
  longer makes Voxling forget the message it typed, so sending it is still
  asked about.

- **Changing an open email works the first time, and in seconds.** "Translate this
  email to Arabic" could end with "could not be copied", the text of a new email
  could need two pastes before it was right and still be called "not confirmed",
  and attaching six files took 39 seconds. Voxling now waits until no other program
  is at the clipboard before it copies or pastes, has a second way of copying, and
  can still work from what the page shows when an email cannot be copied at all
  (it then tells you that pictures, tables and colours are not kept). All the
  files go in through one file window. The text a draft held before is kept for
  the conversation, so "bring back the English one" or "undo that" puts it back
  in a few seconds, without reading a file or asking a model. Reading an
  email back from the page is much faster, and an Arabic numbered list is read
  right. Voxling also reads the whole mail page far less often while it changes
  an email (three or four times, not nine to thirteen), which was most of the
  wait in Gmail.
- **Reading a Gmail draft names the right recipients.** An email with nobody in
  its To box was read as one to "collapsed" (the state of that box, not a
  name), and your own address above the To line could be taken for a
  recipient. Both are read as what they are now.
- **Changing an email never costs you its text.** If you add to a draft after
  Voxling changed it and then ask for another change, Voxling works from the
  email as it is now: your words are translated with the rest, and "undo that"
  brings your own text back. A text kept from one email never goes into another
  one, also in the same browser window. When a change goes wrong and cannot be
  undone, the text from before is kept and can be put back. An email with
  pictures, tables or a quoted message that cannot be copied is left as it is,
  not written again without them. A new email no longer lands in a draft you
  already had open in another window. Two files with names alike are never
  both called attached when one arrived. Your clipboard is put back after a
  copy that brought no formatted text too, and nothing is typed into the
  browser after a job ran out of time.
- **A new Google Calendar event in another week is confirmed at once.** After
  Save, Voxling waited six seconds on this week's page for an event that was in
  next week. It now goes straight to the event's day.

- **"The same on my Gmail calendar" makes the event there.** An event was made in
  Teams and deleted again; asked for the same one in Google Calendar, Voxling said
  "done" and had made nothing. What it did in one calendar no longer counts for
  another, and it never deletes or changes an event when your last words ask for a
  new one. "Gmail", "gcal" and "Google Calendar" all mean the same calendar now. A
  yes to deleting an event in Teams does not count for one of the same name in
  Google.
- **A deleted event is seen to be gone in a full week.** When the calendar said
  "+1 more", Voxling could not tell whether the event had gone. It now compares the
  place where the event was with what is there afterwards. When the calendar has
  changed in any other way, it still says that it could not check.
- **After your yes, you always hear how it went.** You could press Allow, the
  step ran, and Voxling said nothing. Now the voice tells you. If it stays
  silent it is asked once more, and then the result appears above the orb: done,
  not done, did not work, or done but Voxling could not check it. The same goes
  for a no, for a step that takes long, and for two in a row. If you are already
  talking, it is shown and not said over you, and it is never told twice.
- **"Stop" just stops the voice.** Said while Voxling was only talking, it could
  bring "No task is currently running to stop", or the answer simply went on. Now
  there is silence, also for "stop talking", "خلاص", "para", "arrête" and "stop
  maar". A question in the same breath is still answered, and "stop" during a job
  stops the job as before.
- **A deleted event is called deleted, even when the app reports an error.** Teams
  can report an error for a button press that worked. Voxling then said that an
  event could not be deleted when it was already gone. It now looks at the
  calendar first and tells you what is there. The same holds for moving, renaming
  and making an event, in Teams, Outlook and Google Calendar: an error never
  makes Voxling delete twice or save the same event twice. When it can't read the
  calendar, it says that it does not know.
- **"One for each" gives you one for each.** Asked for a summary of six
  articles, each in a Word document, Voxling could make one document with all
  six and tell you that five were missing. It now knows the number from the
  start, does not put several in one document unless you ask for that ("all in
  one document"), and makes the missing ones itself before it tells you it is
  done. Missing browser tabs and charts are made the same way. If one can't be
  made, it says which one and why. You can also pause before the last words:
  "... in a Word document on my desktop" still counts.
- **Documents you already have are not made again.** Asked for an email with six
  documents attached that were there already, Voxling could draft it well and
  still tell you that the documents were missing. It now knows the difference
  between things to make and things you only want to use: read, attach, send,
  open, move or translate. That holds for documents, tabs, sheets, slides and
  emails, in English, Arabic, Spanish, French and Dutch, and for a second request
  you add while it works. "Make six documents and attach them" still makes six.
- **A translated email is called done when it is done.** Voxling read every word of
  the new text back from the page and could still say that it was not sure, only
  because empty lines looked different. The words, headings, list points and the
  direction now decide.
- **A new event lands on the day you said, and Voxling saves it for you.** An
  event for Friday could be saved on today's date in Teams while Voxling said
  Friday. It now reads the day in the form before it saves, puts a wrong day
  right, and looks at the calendar afterwards: the day it tells you is the day
  the calendar shows. In Google Calendar it now saves the event too, instead of
  leaving that to you; with guests it asks once first, because Google emails
  them. "Create the same event on my Gmail calendar" needs no more than that.
- **Voxling does not ask again for what you already told it.** When a job
  stops half way and you say "continue", "try again" or "I signed in", it keeps
  the folder, how many, the site and everything else you said, in all five
  languages. A new request starts fresh. If you give the details while an
  earlier try is still ending, Voxling does that instead of telling you what
  was missing. When a site first wants to know that you are human, or shows a
  cookie or sign-in page, Voxling says so, asks you to do it in the open tab,
  and goes on when you say "continue".
- **A cough no longer stops Voxling.** When you cough, sneeze, laugh, type or
  close a door while it talks, its voice waits for a moment at most and goes on
  where it was. Before, the rest of the answer was gone. "Stop", "wait" and
  their like still stop it as fast as before, in every language; said much more
  softly than Voxling itself talks, they may need saying twice. A cough no
  longer disturbs a job either, and in the quiet it seldom starts an answer.
- **Only words end an answer.** Some sneezes and coughs, most of all several in
  a row, still sounded like a word: Voxling stopped, or said "Bless you" and
  asked whether to go on. Now its voice pauses, and when no words come it goes
  on with the same sentence and says nothing about the sound. This also holds
  while it works on something for you. "Stop" and "shh" still make it stop.
- **Finished work is not done twice.** After clicking through an app, Voxling
  could take the finished job for unfinished and do it again, such as adding an
  expense a second time, or tell you twice about a workbook it had saved. It now
  compares your request with what was really done.
- **Forms and new entries in any app are filled in reliably, and "done" is only
  said once it shows.** "Add an expense of 42 dollars for Taxi and save it", in
  an app Voxling has no special skill for, now goes to the part of Voxling that
  sees the window and checks its own work. In about half of the tries it used to
  click by itself and say "I've added it" too early. After its own clicks and
  typing, Voxling now looks before you hear "done". Single steps ("press OK",
  "scroll down") start as fast as before.
- **A request is no longer lost when the voice says nothing.** Now and then
  Google's voice model answers a request with nothing at all. Voxling used to
  wait about 20 to 40 seconds and then say that nothing had changed. Now it asks once
  more and then does the request itself, usually starting within 7 seconds,
  with the same questions before anything risky. It answers a question in
  writing above the orb. Voxling also hears you better on a busy PC: words you
  said while it was held up for a moment were dropped before.
- **Voxling reads the text on your screen again.** Since "share only one window"
  was added, it had been working from the picture and the list of buttons alone.
- **Apps open at a size you can work in, and window commands work.** Excel,
  Word, PowerPoint and other apps you work in now open maximised when Voxling
  starts them, on the screen you are using. Small tools such as Calculator keep
  their size, and so does anything you already had open. "Maximise it", "make
  Excel full screen", "minimise that" and "put it back" act on the window you
  mean, by voice or typed, also in Arabic, and Voxling tells you what really
  happened.
- **Emails keep their layout.** An email Voxling writes in Gmail or Outlook on
  the web keeps its headings, paragraphs and lists, whatever its length and
  language. "Translate this email to Arabic" and "make it right to left" work on
  any email you have open, and leave its layout, links and signature as they
  were. Right to left needs no Gmail setting any more, and Voxling checks it on
  the screen.
- **Finished work is told as finished.** Before Voxling reports a job it looks at
  what is there: the charts on the sheet, the documents on your disk, the
  windows, tabs and settings it changed. A doubt that a later step settled is
  gone, and a step repeated because its result is there already counts as done
  instead of "Excel says the chart exists". It no longer reminds itself of work
  that is done or does it a second time. When something is missing it says what
  was made and exactly what is not: "five summaries are saved; the sixth page
  took too long". "A pie comparing both and a bar chart for each" is understood
  as three charts, in English, Arabic, Spanish, French and Dutch.
- **Asked to suggest, Voxling asks.** If it says "I'll open..." while you were to
  choose, it is cut off, and offers two or three options with a question.
- **Long lists are readable.** In a list taller than the screen, such as the
  Gemini voices, the last names were drawn on top of the first ones. Every
  dropdown, and the tray menu on a small screen, is now one column that scrolls
  with the wheel, the touchpad, the keyboard or its scroll bar, opens with your
  current choice in view, and jumps to a name as you type it. The list of
  models marks the model you use, and picking the first one works.
- **A new Excel sheet opens alone.** When another program was using Excel in the
  background, Voxling could join that hidden Excel and bring its workbooks onto
  your screen. It now only uses an Excel, Word or PowerPoint that you have open
  yourself, or starts a fresh one. PowerPoint can only run once, so if another
  program is using it, Voxling leaves it alone and tells you.
- **Charts on right-to-left sheets land in the column you asked for.** A chart
  could end a hair inside the next column, so Voxling named the wrong cells and
  the next move started one column off.
- **You only hear the language you speak.** An English speaker could still get
  an Arabic answer, mostly after a web search. The cause was Voxling's own
  instruction, which named Arabic to everybody; it no longer does. And an
  answer in the wrong language is never played now, however often it happens:
  Voxling asks again, then starts the voice again with your language set, and
  you get the answer to your question. If even that fails it says so on the
  screen. Changing language yourself, or asking for another, still works.
- **A slip into another language no longer costs you the answer.** If Voxling
  starts in the wrong language it stops at once, usually before you hear it,
  and answers your question in yours, with no apology and without you asking
  again. It also slips less: an Arabic page in front no longer pulls an English
  conversation into Arabic. "You didn't answer my question" now gets the answer
  to your earlier question.
- **Voxling asks and listens to your answer properly.** A job on the screen no
  longer freezes at "Waiting for you" after you answer. "Yes, but change the
  subject first" is no longer a yes: nothing runs, and Voxling makes the change
  and asks again. A message it fills into a chat box always asks before it is
  sent. A question you ignored lapses after five minutes and with Esc twice. If
  the window moved while Voxling waited for you, it looks again and doesn't
  click the old spot.
- **Calendar events land on the day and hour you said.** Phrases such as "next
  week Tuesday", "the Friday after next", "tonight at 12", "vanavond om 8 uur"
  or "ce soir à 8h" gave the wrong day or hour. They are now right in all five
  languages, and when your words can mean two days, have already passed, or
  aren't understood, Voxling asks one short question instead of guessing.
  When Voxling had to work the day out from your words, it says the exact day
  and time and waits for your yes before saving.
- **Smoother first minutes.** The Ask panel fits low and scaled screens: the
  request box, Stop and End always show, and the newest step or the result is in
  view. Setup accepts both kinds of Google key and waits while Google switches a
  new one on; it says what a free and a paid key mean for your privacy and your
  wallet, and asks before going on with a key that was refused. With a free
  Google key, work on the screen goes on without Google's screen control, or
  says why it can't. A muted conversation says "Muted".

- **Teams events open in the right Teams and are saved.** On a PC where an old
  Teams still answered Teams links, the event opened in the old app and was
  never made. Voxling now opens the new Teams, checks the form, and saves an
  event without guests, then confirms it on the calendar; it never says
  "saved" without seeing it. "Team's calendar" means Teams. When the calendar
  you named or have in front can't be used, Voxling asks before using another
  one, and it opens Google Calendar only when you name it.
- **Voxling never stays stuck.** Starting a conversation can no longer hang:
  every step of a start and an end has a time limit, and when one runs out
  the orb says "Couldn't connect — tap to try again" and comes back to rest,
  so the next tap starts a new conversation. "Paused" (after you moved the
  mouse while Voxling was using it) now ends with its conversation and goes
  when you say "continue". An unexpected error ends the conversation and
  tells you, and Voxling keeps running.
- **"A chart for debts and a chart for assets" makes exactly those two.**
  Voxling now charts columns by their header ("Debts", "Assets"), makes one
  chart per series when you ask for them separately, titles each with its
  series and puts them side by side without covering anything. Each chart
  reports what it really shows, read from Excel, so a chart with the wrong
  data is no longer called done. Data label places in plain words ("outside
  end", "on top", "centre") work on every chart type.
- **Conversations cost less per reply.**
- **"Open Paint and draw three circles" just draws them.** Drawing on Paint's
  canvas no longer asks where to save, and saves no file unless you ask ("draw
  a cat and save it"). "Don't save it" or "just draw it" now answers the
  question, in every language. Voxling asks at most once more if it doesn't
  understand you, and never claims it chose a folder itself. Drawings go
  through the drawing tool, never a slow screen job.
- **Conversations cost less per reply, and the cost shown is the real one.**
  Every reply of the live model re-reads the whole conversation, so Voxling
  now sends a much shorter standing instruction (25 KB instead of 43 KB): the
  rules for decks, drawing, email, calendar, YouTube, installs and the like
  come only when that kind of work starts. Long conversations are trimmed
  earlier, and screen pictures go out less often while a step is still
  running.

- **Installing a program is smooth and honest.** Once you say yes to an
  install, Voxling says it has started ("Installing Grok Build, this can take
  a minute") and gives a short update while it runs, instead of going quiet,
  and never asks you twice. It checks the program is really there and starts
  before calling it installed: "Grok Build is installed (version 2.0.25); it
  now needs you to sign in", or exactly why the install failed, and it never
  says "done" after a step that failed. Windows opened from the Start menu
  find a newly installed command-line tool right away. Pasting an official
  install command into a terminal asks first; other download-and-run commands
  are refused with the same reason everywhere.
- **"Open 5 tabs" and "open these 5 websites" open exactly that.** Voxling
  opens several pages, or a number of new tabs, in one go through your
  browser itself, then reads its tab strip to check they are all there. After
  an interruption, "continue" opens only what is still missing instead of
  starting over (it opened 7 tabs for 5). Typing an address into a browser's
  address bar now replaces the one there instead of adding to it.

- **Charts go side by side when you say so, and no extra charts.** "Put them
  side by side" now always lays the charts out in a row (and "on top of each
  other" in a column), and Voxling reads the layout back from Excel before it
  says it is done. A request makes only as many charts as you asked for, even
  when the model tries again with other cells. Saving a workbook you opened, or
  one Voxling made, no longer asks first, and "save it and attach it to an
  email" runs as one job without stalling on the save.

- **Voxling never types or runs a command in a terminal without asking.** It
  now recognises terminals inside other apps (VS Code, Cursor, Grok Build, the
  Claude app and other apps built on xterm.js), not only PowerShell and Command
  Prompt. Typing, pasting or pressing Enter in any terminal shows the exact
  command and waits for your yes, even with Allow everything on. "Copy the
  command" now only copies it, and winget installs always go through the
  install step that finds the real package, never a guessed name.
- **Several charts are moved and separated in one go.** "Move them to the right and
  separate them" places every chart one under another (or side by side) beside the
  data, reads each chart's place back from Excel and checks none overlaps another
  or the data. A new chart no longer lands on top of the one already there, and a
  later "move" or "recolour" changes the charts made in the conversation instead of
  adding more. When a request is stuck, Voxling now tells you where it stands and
  asks whether to try again instead of going quiet.
- Pasting text with a command in it into Notepad, a document or a chat no
  longer refuses; only a command window asks first. Voxling now tells a
  Linux command from a Windows one and never offers the wrong one.

## [0.5.4] - draft release

### Added

- **See where the money goes.** Settings > Spending has "See the details", a
  window with a bar for each day (this month, the last 30 days or an earlier
  month), what it went on, which service, the costliest conversations (each
  opens in History), what a conversation and an hour of conversation cost,
  an estimate for the month's end and your limits. "Export as CSV" saves the
  record of the days shown. With a Voxling subscription the same places show
  your plan, the share of this month's allowance used, about how many hours
  of conversation are left and the day it resets, and never dollars.
- **With a Voxling subscription, the AI is simply Voxling.** Settings, notices,
  the spending window and its CSV export, History, setup and the doctor name no
  AI model or company; the conversation voices have plain names ("Voice 3:
  Warm"); and Voxling answers "which model are you?" as Voxling's assistant.
  Setup has "I have a Voxling key". With your own key everything shows as before.

### Fixed

- **"Done" is checked faster and more carefully.** Voxling now asks Google's
  decision model first whether the screen shows your request done. It answers
  in about half a second, a fifth of the cost. A "done" needs it to be at least
  97% sure, and the text read back from the box you were editing has to agree.
  When it is less sure, a second model looks, and if neither is sure, Voxling
  says it could not confirm. In a test of 28 windows the old check called two
  left-to-right Arabic emails "done" where right to left was asked; the new one
  never said done wrongly.
- **No more blindness when a window's fields can't be read.** If Voxling could
  not check the window in front for password fields, it sent no picture at all,
  which left it blind in Gmail. Now it reads the picture on your PC, paints over
  password, PIN and card fields, and sends the rest. It still holds the picture
  back on sign-in pages, or when it cannot read the window's language.
- **A sharp look when it matters.** When Voxling reads the screen or checks
  its work, the live model also gets a sharp picture of the window in front,
  and the whole text of the box being edited.
- **A dropped connection no longer ends the conversation.** When the line to
  Gemini Live dropped in the middle of a job, Google sometimes still held the
  old connection and refused the reconnect, and Voxling gave up. Now it waits
  and tries again. If Google still holds the old connection, Voxling starts a
  new session and tells it what was said, your request and the steps already
  done. The screen says "The connection dropped for a moment. Voxling is
  back." and the job carries on.

- **Changing a Gmail or Outlook email body now replaces it, once.** Voxling selects only the body and pastes the
  new text over it, without your keyboard. Then it reads the body back: exactly one copy, nothing of the old text
  left. Your clipboard is put back afterwards. A translation replaces the body and is never added to it. Arabic
  comes out right to left. Voxling says it is right to left only when the screen shows it. Voxling no longer pastes
  into an email body that already has text, and a new email is read back from the page.
- **One Word document per job.** Asking again ("more detailed", "in Arabic", "put it in a Word document") changes
  the document Voxling made instead of making a second one. A separate copy is made when you ask for one.
- **Saving a new document no longer asks a needless yes/no question.** A document that was never saved goes where
  you said ("on my desktop"), or Voxling asks where to save it. Reading a document Voxling just made needs no
  approval.
- **Voxling says "done" only when it is close to certain.** Its screen check now asks whether the change is fully
  and exactly there: nothing doubled, nothing old left over, the right language and direction. It never says yes
  when it couldn't see the window. Otherwise Voxling tells you what it did and what it could not confirm.
- **New:** Voxling can read the email open in the browser (to, subject, body, attached files) before changing it.

## [0.5.3] - draft release

### Changed

- **Grok and Cursor are one connection: Grok Build.** The Cursor app was renamed
  Grok Build, so Settings > Connections now shows one "Grok Build" card, with a
  small "formerly Cursor" note. It uses whichever command-line tool is on your
  PC: the Grok Build CLI or Cursor's agent CLI. If only the desktop app is
  there, the card says it needs its command-line tool, and **Get it** opens the
  Grok Build CLI page. "Ask Grok …", "Ask Cursor …" and "Ask Grok Build …" all
  reach it. If you had turned on, approved or set up Grok or Cursor, Grok Build
  keeps that.

### Fixed

- **Voxling keeps speaking your language when you ask for text in another one.** Asking in English for an
  Arabic email body (or a French translation) no longer switches the conversation to Arabic: Voxling writes
  the Arabic and keeps talking to you in English, and corrects itself at once if it slips. "Talk to me in
  Arabic" still switches. Changing an email Voxling opened now changes that draft instead of opening a second
  one, and an Arabic body is set right to left; Voxling says it is right to left only when it could check it.

## [0.5.2] - draft release

### Changed

- **Arabic is written in Tajawal.** With the interface in Arabic, every window,
  menu, caption and bubble on the orb uses Tajawal. Arabic words anywhere else
  use it too, in any interface language: what the orb hears and says, the live
  conversation, history, what you type in the panel and language names.
  Words in Latin letters keep the usual font. Tajawal (SIL Open Font
  License) comes with Voxling; if its files are missing, Arabic falls back to
  Segoe UI as before.

### Fixed

- The last blue left over from the old orb is gone: an unused table of state
  colours is orange now, and the old "aurora" name for the orb's colours is
  removed. Every orb, at every size and in every state (the overlay, the small
  orb at rest, the tray icon, the panel and setup), paints orange; a test
  checks this.

## [0.5.1] - draft release

### Added

- **Talk with any AI service.** Live conversations now work with Claude, Groq,
  OpenRouter, and models on your PC through Ollama or LM Studio, not only Gemini
  and OpenAI. Voxling listens, your model thinks with the same tools, and
  Voxling speaks the answer sentence by sentence; you can talk over it to stop
  it. Hearing uses the service's own speech-to-text where it has one, else
  Whisper on your PC; speaking uses the service's voices or Windows voices. With
  a model on your PC nothing leaves the PC. Settings > Conversation has a new
  "Who holds conversations" card and says these are slower: Gemini and OpenAI
  answer quickest.

### Changed

- **The orb is orange liquid glass**, to match the logo: a glass ball with
  molten orange inside. Each state is told by motion and a sign, not by colour
  alone; the tray icon follows.
- **In the background** now says it leaves your mouse alone and asks first when
  a step needs the mouse.

## [0.5.0] - draft release

**Vayke is now Voxling.** Same app, same logo, new name. Installing 0.5.0 over
Vayke replaces it in place: your settings, history, memory, workflows and saved
keys move to the new name by themselves on first start (`%APPDATA%\Voxling`,
`%LOCALAPPDATA%\Voxling`, `Voxling:` in Credential Manager), the old Start menu
and startup entries are replaced, and "Vayke" still works as a name to call it by.

### Added

- **Allow everything (expert).** Settings > Safety can stop Voxling asking before
  ordinary risky actions. Money, passwords and codes, sensitive personal data
  and security changes still ask every time.
- **Excel total rows**, and sorting by any column (number, header or letter).
- **Your browser.** Voxling uses the browser you name, else your default, and asks
  when unclear. Gmail and Outlook on the web get file attachments.
- **"Let screenshots show Voxling"** in Settings > General, on by default.
- **Where to save.** Voxling asks once per request where to save what it makes,
  unless you said; Settings > General > Saving files sets the default folder.
- **Command-line apps as connections:** ready-made Grok, ChatGPT (Codex) and
  Antigravity entries, and a clearer Connections page with Try it and a guided
  Add your own.
- **Code in your editor:** Voxling writes code to a file and opens it in VS Code
  instead of typing it.
- **Signs on the orb** explain themselves on hover, and a click changes them.
- **Talk while working** in Settings > Conversation. "A little" (the default):
  Voxling says its plan, speaks only at long steps, problems or questions, then
  says the result; every step still shows above the orb. "A lot" narrates each
  step as before.
- **One step for common jobs:** find, open and read a file; Excel data into a
  summary in a new Word document; an email draft with files attached.
- **Request timings in the log** (times and counts only), and
  `scripts/request_times.py` to summarise them.
- **Answers read aloud in your conversation voice.** Settings > Voice >
  "Reading answers aloud" says it is for typed requests and hold-to-talk, links
  to the conversation voice, and offers "Same voice as conversations" (Gemini
  or OpenAI, the new default), Windows voices or OpenAI voices. A cloud voice
  that fails hands that reply to a Windows voice. Settings left at the old
  default move to the new one; a Windows voice picked by name stays.

### Fixed

- **Connections that work on a real PC, on a simpler page.** ChatGPT (Codex) no
  longer fails with "exit code 1": it leaves out your own Codex settings and
  plugins, and retries once with a model your account can use. Antigravity's
  invalid mode is gone. New Claude and Cursor entries. Each app has one card
  with one button for the next step (Get it, Turn on, Sign in, Try it), errors
  in plain words, and the technical part under Details. Online apps no longer
  need the "voxling[connections]" extra: it is a normal part of Voxling, and an
  older source install gets an Add connections button.
- Voxling stays in English when you speak English, even with an accent, through
  long jobs and its own reminders. Arabic speakers still get Arabic.
- In a noisy room, Voxling answers about 2 seconds after you finish a request
  instead of waiting for the noise to stop.
- "How many" questions get the true count of files, say whether subfolders
  were included, and say "at least" when counting stopped early.
- A file still open in PowerPoint, Word or Excel can be attached to an email:
  Voxling attaches a copy with the same name and leaves your document open. When
  Windows says a file is in use, Voxling attaches a copy instead, or says why it
  could not and what to do.
- "Make a presentation and email it" is faster: Voxling attaches the deck it just
  made by name instead of searching the disk for it, and remembers which way of
  pressing the attach button works in your browser.
- Finding files is much faster: Windows Search first, then your usual folders,
  then a full search, with the same privacy rules. Searches by file type no
  longer come back empty.
- Small slips in how the model writes a request are fixed when the meaning is
  certain; anything else is refused with the right names, never guessed.
- Private mode can be left by voice, in all five languages.
- Voxling stays in your language and dialect, and stops talking when you talk.
- At a conversation spending limit, Voxling asks whether to raise it.
- Jobs no longer go silent in a noisy room; approvals are asked aloud; an error
  is said instead of ending the conversation.
- YouTube: "go to minute 10" and summaries stay in the tab already playing.
- Sorting a table keeps the header on top and the totals underneath.
- A summary of a file goes into a new Word document on the first try.
- Files Voxling has just made now attach to email drafts. A Word, Excel or PowerPoint file that
  was never saved is saved first, and that file is attached. Outlook on this PC is used first
  when it's set up. In the browser, Voxling waits for the page to finish loading before pressing
  the paperclip, then retries, and asks once before using the real mouse as a last try.
- Gmail and Outlook on the web attachments are really attached and checked; a
  file path can never be typed into To, Cc, Bcc or Subject.
- Voxling sees windows that are slow to read, like VS Code, again.
- Voxling keeps the Arabic dialect you speak, and uses Modern Standard Arabic
  when unsure, instead of drifting into Egyptian.

### Security and privacy

- Password boxes, PIN and code fields and Windows sign-in windows are blacked
  out of every picture Voxling sends or saves, live pictures included. A window
  that can't be checked is not sent.
- With "Ask before risky actions" off, money, passwords, personal data and
  security changes still ask.
- If today's spending can't be read, nothing paid starts.
- A custom app connection shows the exact program it will start and asks once.
- A command's exit code alone no longer counts as proof that it worked, and
  programs a command started are checked after a timeout or stop.
- Setup asks how Voxling should start and whether it may use your saved
  preferences, and says where history is kept.

## [0.4.0] - draft release

### v0.4.0

#### Added

- **Receipts.** Every job ends with a short list of what changed (checked or
  not confirmed), what was not done and why, and where to find the result,
  in the panel and in History.
- **Undo.** "Undo that", by voice, typed or from the receipt, reverses the last
  job's reversible changes: files, desktop icon layout, system settings,
  window positions, and Excel, Word and PowerPoint changes (from a copy taken
  just before, restored only after asking).
- **Workflows.** Save a job or a description as a named workflow and run it by
  voice in any of the five languages, or rehearse it in Practice. Settings >
  Workflows edits, imports and exports them. Every step keeps the usual
  safety checks and spending limits.
- **Private mode.** No history, memory, request text in logs or saved pictures
  while it is on; everything is forgotten when the conversation ends.
  "Private and on this PC only" refuses every online service.

### v0.2.0

#### Added

- **Verified completion.** Voxling says a job is done only with evidence: a
  skill that read its change back, or a quick check of the screen. The orb
  and History show **Done ✓ (checked)** or **Finished, not confirmed**.
- **Cost line and spending limits.** A live estimate of what a conversation
  has cost so far. A new **Settings > Spending** page shows today's and this
  month's costs and sets limits per conversation ($1.00 by default), per day
  and per month. Voxling warns at 80% and stops at the limit. Spending is
  recorded on your PC only, with no content.
- **Quick commands in more languages.** Arabic (Modern Standard, with
  Egyptian, Gulf and Levantine forms), Spanish, French and Dutch, alongside
  English. New in every language: volume up, volume down and mute.
- **Share only this window.** From the tray menu, the panel, or by voice
  ("only look at Excel"). Everything else is greyed out before it is sent,
  and actions outside the window are refused.
- **Settings > Apps.** Set each app to Allowed, Ask first or Blocked, and
  hide a blocked app from Voxling. Password managers and banking apps start at
  Ask first.

### v0.1.1

#### Fixed

- Commands end every program they started, on a timeout, a stop or quitting
  (Windows Job Objects).
- The **Let the AI use my memory** setting is enforced on every request.
- Practice mode saves nothing.
- History records how each run really ended: finished, interrupted, failed
  or gave up.
- App connections: a refused sign-in shows **Sign in again** or **Replace
  key**; every tool an app offers can be reached; long tool schemas stay
  valid JSON; and each app connects once at a time.

#### Added

- The whole test suite runs on Windows on every push and pull request, and
  before any installer is built (`.github/workflows/tests.yml`).

## [0.1.0]

The first preview.

- Live voice conversations with an on-screen orb: Gemini Live by default,
  OpenAI Realtime as an option. Interrupt any time. Typed requests and
  hold-to-talk too.
- Four modes: Practice, Show me how, In the background, and Use my mouse.
- Background skills: files, Excel, Word, PowerPoint (editing in place), Outlook
  drafts, system settings, media and YouTube, the web, sorting the desktop,
  and commands that ask first.
- App connections through official MCP servers: Todoist, Notion, Jira and
  Confluence, Linear, and GitHub.
- Image generation with Gemini or OpenAI, web search in Gemini conversations,
  and the camera on request (off by default).
- Personal memory kept on the PC.
- Arabic conversations that follow the user's dialect. Screens in English,
  Arabic, Spanish, French and Dutch.
- A screen worker for precise multi-step jobs in apps without a skill.
- Many model choices: Gemini, OpenAI, Claude, OpenRouter, Groq, Ollama,
  LM Studio and OpenAI-compatible servers.
- `voxling --doctor` to check a PC, and `voxling --shortcut` for a desktop
  shortcut.
- A Windows installer built from `packaging/`, for the current user only.
