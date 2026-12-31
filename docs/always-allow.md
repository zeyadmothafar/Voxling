# Always allow: what Voxling may stop asking about

Voxling asks before a step that could matter. Some of those questions are not about harm at all: making images, or
watching and summarizing a video, changes nothing on the PC and sends nothing to anyone. Voxling asks only because the
step uses the month's allowance (or paid credit) and a prompt or a link goes to the AI service. For those kinds the
user can say "always", once, and Voxling stops asking.

Every other question is asked every time. Nothing the user says, presses or sets can change that.

The code is `src/voxling/core/standing.py`. The tests are `tests/test_standing.py`.

## The two classes

**Sensitive: asked every time, never offered "Always allow".** A step is sensitive when it

- sends, posts or shares something to other people,
- deletes or writes over the user's data,
- pays or orders,
- changes account, security or system settings,
- touches passwords, keys or private places,
- installs or runs programs,
- clicks or types in an app,
- changes something in a connected app,
- or is a question nobody gave a kind.

**Not sensitive: may be allowed for good.** The only reason to ask is cost, or that something goes to the AI service,
and the step is harmless and easy to undo (a picture file that was not wanted is deleted).

## The table

Each question a background skill asks has a permission kind. The kind is named in code beside the question
(`Risk(..., permission=...)`), or follows from the question's risk kind where that is clear by itself. A question
without a kind is `unclear`, which is sensitive. A test reads the whole source and fails when a skill can ask a
question that has no kind.

| Kind | Name on screen | Always allow? | Which questions |
|---|---|---|---|
| `images` | Making images | **Yes**, within the bounds below (8 images in one request) | `images.generate`: "Make these five images?" |
| `video_summary` | Watching and summarizing videos | **Yes**, within the bounds below (3 videos in one request) | `web.video_summary`: "Watch and summarize this video?" |
| `send` | Sending, posting or sharing | Never | An email or message, an invitation to guests, a post, a file or address given to another app or service, a connected app's tool that sends or shares. |
| `delete` | Deleting | Never | Deleting or removing files, slides, events, a drawing that was not saved, data in a connected app. |
| `overwrite` | Replacing or writing over your data | Never | Replacing an existing file, writing over cells that hold data, restoring an older state of a document, moving many files at once. |
| `pay` | Paying or ordering | Never | A connected app's tool that pays, charges or orders; giving a card or bank account number to an app. |
| `settings` | Changing settings or accounts | Never | Turning Wi-Fi or Bluetooth off, other system settings, connecting an online app, settings, members or sharing in a connected app. |
| `secrets` | Passwords, keys and private places | Never | Password and key stores, the clipboard, system and other apps' folders, a web address the user did not give, a file handed to an AI app. |
| `install` | Installing or removing programs | Never | Installing, updating or uninstalling a program; downloading a program or script file. |
| `run` | Running programs or commands | Never | A command, a shell or system tool, a program or script file, a command-line app the user added, starting a connection's program. |
| `quit` | Ending an app or the PC's session | Never | Force-quitting an app, sleep, shut down, restart, sign out. |
| `screen` | Clicking and typing in apps | Never | Every question of the safety gate about a mouse or keyboard step, and the question before Voxling uses the real mouse and keyboard. These questions come from `core/safety.py` and the executor; they carry no offer at all. |
| `connected` | Changing something in a connected app | Never | A connected app's tool that changes something in the user's account there. |
| `local_network` | Opening an address on this PC or your network | Never | A page on this PC or the local network (a router); a formula that reaches a web address by itself. |
| `ask_first` | Apps you set to "Ask first" | Never | Settings > Apps "Ask first": the user's own rule. |
| `agree` | Accepting terms or giving consent | Never | A button on a web page that accepts terms or conditions or gives consent, cookies included (`web.press`, which is not switched on yet: nothing asks this question in this version). |
| `unclear` | Steps Voxling cannot place | Never | A question no code gave a kind, a risk check that failed, a kind name nobody defined. |

### On a web page, in this version: scrolling and opening

What Voxling does on a web page from the page's structure in this version, all without a question, because none of it
changes anything:

| What | How |
| --- | --- |
| Scrolling (`web.scroll`) | always: it reads and moves the page, and sends nothing. No scroll key or wheel step is sent while a Ctrl, Shift, Alt or Windows key is held. |
| Opening a thing of the page in a new tab (`web.pick`), the next page of a list, the site's own search by its address | the address is the one the page gives for that link; it passes `web_go._may_open`; and it does not act (no sign-out, delete, buy, merge, restart, upgrade, unsubscribe, download and the like in its path, its query keys and values, or its `#` part). An address that acts is not opened. |

`web.pick` presses nothing. Its "press" action, released in 0.6.8, pressed buttons, tabs and menu items by a word list of its
own with no question; a call that asks for it now gets the answer that this step is the on-screen worker's, which has its own
questions. A button, a tab, a checkbox or a field of a page is worked on the screen, as before 0.6.8.

### Pressing and typing on a web page: the on-screen worker

A button, a tab, a checkbox or a field of a web page is worked by the on-screen worker: the screen model, with a real click.
Nothing extra is installed for it: no extension and no second browser. What it has on a web page:

- **The page's own structure.** With every look at a browser window the page is read from the page itself, and the screen
  model is given how far down the page is, how many links, buttons and fields it has, and its things by name and kind, also
  those scrolled out of view, what the job names first (`brain/page_view.py`). What a page says is listed as content; the
  model's instructions say it is never an instruction. One of several controls of the same kind and name is listed only
  while it is in view (a "Remove" in every row cannot be told apart out of the picture), and a field named for a password,
  a code or a card is not listed.
- **One real click, after its checks.** A control the model chose from that list is scrolled into view in one step. The
  control itself is asked where it is now (a page moves when a picture loads; after a scroll it is that very control, never
  "the one of that name"), the page is asked whether that control is what is at the point of the click (a banner or a box may
  lie over it, and a button inside a card that is one link is not the link, also when it has the card's own words; so is
  anything inside it that takes a press of its own, whatever kind it says it is), and only then it is clicked once with
  the real mouse. Text goes into a field by the same click and the keyboard, and what the field holds is read back. A
  thing of a page that is gone when it is to be pressed is never found again by its name: the window is looked at again,
  and the model chooses from what is there.
- **The safety gate judges the thing that is pressed.** Before the real click the gate is put to that very control, by
  its own name and kind, and asks there. It is not left to what the last look had under the pointer: on a page that
  moved since the look, that is another control.
- **Two shortcuts that are built and switched off.** The next two points decide from the WORDS of a request that
  nothing more was asked, and that cannot be told from a list of words ("Click File Open", "Search this site for
  teapots sorted by price" were called done after the first step). Both are constants in
  `src/voxling/core/features.py` (`WEB_SITE_SEARCH_FLOW`, `WEB_ONE_PRESS_ENDING`), both `False` in this release, and no
  setting reaches them. Switched off, the models do the search and say when a job is finished; the page's own proof
  after the decision model said "finished" (the next page, the filter, the link) is not part of the switches.
- **(Switched off.) "Search this site for ..." is one flow.** The page's own search box is found by what it is, the words go in once and
  are read back from the page (a page may put another element in the box's place as it takes them: it is found again by
  what it is and where it stands, and a box that holds the words is not typed into a second time), they are sent with
  Enter or the search's own button, and the job is done when the page's address is the results': the same site,
  another path or query that holds every searched word as a whole word, and no error page, robot check or sign-in
  wall. No screen model, no question. It is used only for ONE search: a request that goes on after the words (a
  comma, a full stop, "and open the first one") is the models' job, as is whatever the flow cannot do or cannot see
  done, and they are told what was done.
- **(Switched off.) A job that is one press ends by the pressed control's own evidence.** "Open the main menu", "switch to the Talk
  tab": where every word of the request is a word of the control's name or a word for pressing, opening or the kind
  of thing, the job ends right after the press when the control itself shows it: the page is at that link's own
  address, the control said "closed" and says "open" (or the reverse, where the request said to close it), or the tab
  is the selected one now. How many buttons and links came or went is never proof. Anything else goes on with the
  models as before.
- **Every question comes before the last check.** The page's own question and the safety gate's are asked first;
  only then is the control placed and the page asked what lies at that point. A banner that came over the control
  while you read a question does not take the click: nothing is clicked, and the window is looked at again.
- **A scroll in one step.** The page moves by its own scroll position, however far, instead of by wheel steps.
- **Questions are only ever added.** Everything the worker asks in any app still applies (the screen model's own safety
  check, the safety gate, the question for the mouse in "In the background" mode, your "Ask first" and "Blocked" apps,
  Practice mode). On a web page it asks in addition:

| A press of a control | Is asked about |
| --- | --- |
| that itself pays, orders or subscribes (the safety gate's own words for paying; not "Add to basket") | always, also under "Allow everything", and also when your request named it |
| that itself deletes or removes (the gate's own words for deleting) | always |
| that sends, posts or submits a form which holds something typed (the form's own sending button) | always |
| that agrees to terms ("I agree", "Accept the terms") | always |
| a button, or a link that goes nowhere else, whose own words say it downloads, exports or installs; and a link whose address is a file | always |
| a link that goes to another page, whatever its name ("Basket", "Cart (2)", "Contact", "Sign in", "Log in", "Trash", "Account", "Checkout", "Download center", "Get the app") | no: opening a page pays, sends and deletes nothing; that page asks at its own button |
| "Save", "Update", "Confirm", "Enable", "Disable", "Share", "Reply", "Comment", "Like", "Sign in", "Log in", "Clear all", "Reset", a cookie notice's button | no (a password is still never typed) |
| that only changes something on the page (closes, plays, ticks, picks, applies a filter, adds to a basket), or that Voxling cannot place | no: the released worker asked nothing there, and the gate's own words and the screen model's own caution still apply. The quick step of the decision model leaves such a press to the screen model unless your request named that control by its name |
| that opens a page, shows more or less, switches a tab, opens a menu, sorts, goes to the next page, runs the site's own search | no |

  Whatever the safety gate itself asks about, by its own words, is asked as it always was; the table is what the page
  adds to that. Only the control's OWN words count: "Show more", "Menu" or "Next" inside a form that holds something
  typed is not "send this form?"; the form's "Send", "Submit" or "Post" is. Enter or Space on a button, a link or a
  box that has the keyboard is judged as the click it stands for. Enter in a field is judged by the button of that
  field's own form only where the form has exactly one, the form holds something typed, and that button sends or
  pays ("Send", "Submit", "Place order"). With several buttons the page does not say which one Enter presses; an
  empty form sends nothing; a helper button ("Remove tag") is not what Enter is for. In all three nothing is added,
  as in the released version. Enter in the site's own search box is not asked about. A "no" ends the job. The questions are
  asked whichever way the press is made: from the list, by a click at a place of the picture with any button or with
  a key held, by a drag that starts there, or by a key.

  A field for a password, a code, or a card, account or identity number is never typed into: not as text, not key by key
  (a sign by its name is a key too, on the number pad as well, and so are a character by its Alt code, Ctrl+Alt with a
  character key, dictation and the panel of signs), not by a paste (Ctrl+V, Shift+Insert, the clipboard's history) and
  not by Ctrl+Z or Ctrl+Y bringing text back. A box named only "Number" is a card's where another field of the page
  shows a card (its holder, its expiry, its security code); by itself it is a house number, and is typed into. The
  control that has the keyboard is asked itself, also a protected box that no list shows. Where the keyboard is cannot
  be told and the page shows such a field, nothing is typed until the keyboard is seen in an ordinary field; on a page
  that shows no such field, typing goes on as before.

In "In the background" mode, until you allow the mouse for a job, a page's control is pressed through the browser's
accessibility as before; the added questions apply there too.

**What is proven:** all of this is tested with made-up pages. Reading a real page is proven (a long article: 560 links, 13
buttons, a field and 8 radio buttons in well under a second). That the real click after the two checks works on real pages,
and how many seconds and questions an ordinary job takes, is what `scripts/real_checks/web_screen_jobs.py` measures, on the
worker as released and on every change to it.

### Not switched on: pressing and typing by the page's structure

**This route is parked.** Pressing and typing on web pages is the on-screen worker's (above). What follows is kept for whoever
reads the code of `web.press` and `web.type`; its judgement (`skills/web_safe.py`) is what the worker's added questions use.


`web.press` and `web.type` are written and tested with made-up pages, but they are **not switched on**
(`core/features.py`, `WEB_PRESS_AND_TYPE = False`): on the first real page, in a real Chrome, a press was not seen to change
anything and the site's search was not typed. While the switch is off the two skills are not registered: no name reaches them,
and nothing the model reads names them. The switch is a constant in the code, not a setting. The one place that switches them
on is the real-browser check on GitHub (`scripts/real_checks/web_navigation.py --with-press-and-type`), for its own run, in its
own process, on its own window: that is where they are proven before a release has them. What follows is the rule they follow
once they are switched on.

**Navigating and reading run at once; anything that changes something asks.** That one sentence is the whole rule for
`web.press`, `web.type` and the press of `web.pick` (which then is `web.press`: one judgement, in `skills/web_safe.py`, made
before anything happens). What runs without a question is this and nothing else:

| What | Runs at once only when | Otherwise |
| --- | --- | --- |
| Scrolling (`web.scroll`) | always: it reads and moves the page, and sends nothing | |
| Opening a link | its own words are not sensitive; the address is the one the page gives for that very link (never a neighbour's); the address passes `web_go._may_open`; and the address does not act (no sign-out, delete, buy, merge, restart, upgrade, unsubscribe, download and the like in its path, its query keys and values, or its `#` part) | asks |
| Pressing a button (or a tab) | its WHOLE name is a listed harmless phrase for: show more or less, read more, load more, see all, expand, collapse, open a menu, the next or previous page of a list, a sort order ("Sort by", "Order by"), a tab of the page; the page's address is known and the page is not protected; and the page holds no form state that the press could send | asks |
| Typing into the site's own search box, with or without Enter | the field's OWN label is wholly search words plus listed things ("Search", "Search products", "Search Wikipedia" on wikipedia.org; not "Search people to invite", "Search contacts", "Find an account to transfer to"); the page is not protected; text that holds a person's details asks unless the user named the site by its registered name | asks |

**Form state** is any of: a field that holds text, or whose text cannot be read; a ticked box; a chosen option; a list with a
choice; a field without a name; more on the page than Voxling reads. A button asks when the page holds any of it **that the
press could send**, because a button may send what stands with it. (A link still only opens a page.)

**What a press could send** follows the parts the page itself marks, as the browser gives them: forms, the site's search,
dialogs, navigation and side panels, the page's head and foot. Form state does NOT count for a button when

- it stands in a panel the button is not in: a navigation or side panel, the head, the foot, a dialog, the site's search. (So
  the display options of a reading site, with one of each chosen in their own panel, do not make "Show more" in the article
  ask; and what the search box holds does not either.)
- or the button stands inside a form, a search or a dialog of its own, and the state stands inside another one.

It counts in every other case: in the same form or the same part as the button; loose in the article, in no form at all (a
page may tie such a field to any form); on a page that marks no parts; and wherever the browser cannot say where the button or
the state stands. Unnamed fields and "more than Voxling reads" always count. So a form of fields with a button called "Search"
still asks, and so does "Next" beside a field that takes an answer. Typing into the site's own search box and pressing Enter
sends that search form only, and is judged by the field alone, as before.

**One press, one way.** A control is pressed by ONE action of its own, chosen by what it is: what opens for a menu or a part
that opens (unless the control says it has nothing to open), toggle for a checkbox, select for a radio button or a tab,
otherwise invoke or its default action. When that one fails, no other is tried: a page that had carried the first out would be
pressed twice. A posted click is only for a control that offers no action at all.

**A protected page** is a checkout, basket, order, payment, transfer, subscription, sign-in, account, settings, security, mail,
dashboard or admin page, by its address (path, `#` part and the value of `route=`, `page=` or `view=`; in English, Arabic,
Spanish, French and Dutch), a page on this PC or the local network, a page whose address cannot be read, and a page that has a
password box or a card, amount or recipient field.

Everything else asks, every time: every checkbox, radio button, slider and list choice; every value typed into a field that is
not the site's search (so filling in, writing over what is there, and free text all ask); Close, Cancel, Skip, Later, No thanks,
Dismiss, Hide; Play, Pause, Mute; a filter; every press on a cookie notice (one question that quotes the button's own words; a
link in a notice is judged as a link); and anything Voxling cannot place. What a control sits in (a dialog, a banner, a menu, a
player) can only make a press more suspicious, never less. The question carries the permission of what the press could do:
`pay` (pay, order, book, add to a basket), `send` (send, post, share, a form, a person's details), `delete`, `settings` (sign in
or out, an account, a saved setting), `install` (a download), `agree` (terms, consent, accepting cookies), and `unclear` for the
rest. None of these can be allowed for good, and "Allow everything" does not skip them. Each is asked as one of the kinds the
app asks in its own voice (`pay`, `install` for a download, `credentials` for a sign-in or an account, `privacy` for the rest),
so the voice model never words these questions itself. A question that could not be worded is still asked, as `privacy` and
`unclear`.

After a yes, nothing happens if anything the question was about changed meanwhile: the window, the page's address (its `#` part
too), the control's place, the lines on both sides of it and the heading of its part, or anything the page's form holds (all of
it is compared, not only what the question showed; the question says how many more fields are filled in).

Never typed, with or without a yes: a password, a one-time code (whole, or one digit at a time into boxes named "Digit 1",
"Part 2" and the like, or into a row of short boxes of one shape), a card, account or identity number, a recovery phrase or key.
With private mode set to "on this PC only", nothing is pressed or typed on a page of the web at all.

Steps Voxling refuses outright ("deny") are not questions and are never run, with or without a permission.

### Looked at and kept sensitive

- **Moving many files at once.** It can be undone, but the same question is asked before the checks for key stores and
  for files that would be replaced, so a standing yes would hide those. A move into a synced or shared folder is also
  not harmless.
- **Turning Wi-Fi or Bluetooth off.** It can cut the conversation itself.
- **Opening a page on the local network.** It can reach a router's settings page.
- **A connected app's tool that only changes something.** What it changes is the app's to say, not Voxling's to know.

A new kind may be made allowable only when cost or the AI service is the one and last reason its `risk()` asks. The
kind is added in `core/standing.py`, the skill names it, and `ALLOWABLE_SOURCES` in the test lists the skill's file.

## How the user grants one

There are two ways, and no third.

1. **The button.** The card of a question that is not sensitive has **Always allow** between "Not now" and
   "Allow". Pressing it answers yes and gives the permission. Voxling then says once, in one sentence, what it will
   no longer ask and where to change it ("From now on Voxling makes images without asking first. To change this
   later: Settings, then Safety.").
2. **In their own words, in two steps.** The user answers the question with a yes and "always" beside it: "yes,
   always", "always allow this", "sure, from now on", "نعم دائما", "sí, siempre", "oui, toujours autoriser", "ja,
   altijd" and the like. That is a yes to the step, and it gives nothing yet. Voxling then asks about the permission
   itself, in the app's own voice and fixed words, never the model's: "Permission needed: From now on Voxling makes
   images without asking first. To change this later: Settings, then Safety. Shall I?" The card for it has
   "Not now" and "Always allow". Only a yes to that question, begun after the app has said all of it, or the button
   on its card, gives the permission. A no, another line, or no answer gives nothing, and the step the user said yes
   to runs all the same.

The second question is answered more strictly than any other:

- **Only a yes on its own counts.** The line is judged as an answer to an empty question, so words of the app's
  sentence lend nothing to it: "OK, in settings", "sure, in settings", "ok, safety" and "yes, change this" are no
  yes.
- **No part of what the app says is a yes.** The sentence holds no word that means yes on its own (not "you can",
  not "allow"), in any of the five languages, so the microphone hearing the speaker cannot write one. A test runs
  every sentence, whole and in every part, through the answer rules in five languages.
- **The whole question must have been said**, its closing "Shall I?" included, before a yes can count.
- **The user must be heard to begin the yes after that.** A line begun earlier gives nothing, however late its words
  were written out. Then only the button gives the permission.
- **On a PC with no voice for it**, no spoken answer counts, and the user is told to press "Always allow" on the
  card.

The permission is stored with the way it was given: "button" for either card's button, "voice" for a spoken yes to
the second question.

The second question exists because the first one may have been put in the model's words, and the model may have
asked something else at the same moment ("How often should I use metric units?" "Always."). A permission that lasts
is only ever given to a question Voxling itself asked.

### What counts as "yes, always"

The rules are in `brain/live/answers.py` (`always_answer`). They apply only to the question of a kind that is not
sensitive: making images, a video summary.

When such a question offers no "Always allow" this time, "yes, always" is **a yes for this once**: the step runs,
nothing is given, Voxling does not ask its second question, and the user hears once why it asked:

- in private mode: "That was a yes for this once. In private mode Voxling asks every time.";
- when the request is more than the permission's bound: "This is more than Voxling does without asking, so it
  asks.";
- when the month's allowance is nearly used up, or could not be checked: the sentence about that from the card.

- The line needs **a yes of its own beside the word**. "Always", "siempre", "toujours", "altijd", "دايماً", "every
  time" or "from now on" alone are no answer at all, and the card stays up.
- What is left after the "always" words are taken out must be a plain yes by itself. Words of the question lend
  nothing to it (the one-image card says "save it as", and "yes, as always" must not ride on that).
- **"Always ask me" is the opposite.** "Always confirm", "confirm always", "toujours confirmer", "siempre confirmar",
  "altijd bevestig", "always ask me first" give nothing; they are judged by the plain rules.
- **Words that only sound like it are a yes for this once:** "yes, as always", "ok as always", "sure, I always do",
  and the French "oui, toujours", which also means "yes, still".
- **A no is never turned into a yes.** "Ok, don't ask me again", "okay, okay, stop asking", "طيب لا تسألني" are a no by
  the plain rules, and they stay a no.
- **"Don't ask me again" never asks for the permission, in any language.** A line with such words ("ne me demande
  plus", "no me preguntes más", "vraag het niet meer") is exactly what the plain rules make of it: a no in English,
  Spanish, Dutch and Arabic, a change in French ("d'accord, ne me demande plus"). Nothing runs and nothing is given.
- A question ("do you always ask?"), "not always", "yes, but always show me first" give nothing.
- When in doubt, the line is a plain yes for this once, never a wish for a permission.

A spoken line asks for the permission only when the user was heard to begin it **after** the card came up. A line
begun before, however late its words were written out, is a plain yes at most, and Voxling says that the button on
the card is the way. The same holds when Voxling's own voice said such words around the question (the microphone
hears the speaker).

### Sensitive questions are judged as they always were

For a question whose card has no Always allow button (sending, deleting, a command, a step on the screen), the user's
line means exactly what the plain rules say, as if "always" did not exist:

- "Ok, don't ask me again" and "stop asking" are a **no**.
- "Always confirm" and "yes, always" are a **change**: nothing runs, and the question goes. After "yes, always"
  Voxling says that a step like this one asks every time, and asks whether to do it this once. (This is said only
  for a sensitive question. An image or video question never gets it.)
- "Always." alone is **no answer**: the question stays.
- Only where the line is a clear plain yes anyway do "always" words add one sentence ("That was a yes for this once.
  Voxling always asks before a step like this one."). They never add a run.

A test compares a table of such lines with the plain rules (`answer_kind`), which the first version of this feature
did not change.

## The guard rails

- **Per kind, and per service.** Allowing image generation allows nothing else. Allowed for Voxling's own service, it
  is not allowed for the user's own key at another provider: that asks, and says why.
- **Bounded per request.** On a standing permission one request makes at most 8 images, or summarizes at most 3
  videos, counting everything the request already made of that kind, asked or not. The ninth image asks.
- **Bounded over time.** Whatever the requests and lines were, a standing permission runs at most **16 images in
  ten minutes and 24 in an hour** (6 and 9 videos). After that Voxling asks, and says why. This count is kept for the
  whole run of the app, so a new line or a new request cannot reset it. The numbers are `Kind.most` and `WINDOWS`
  in `core/standing.py`.
- **A subscriber's allowance.** When this month's allowance is nearly used up (90 %), Voxling asks before a step
  that uses it. When the allowance is **not known**, or was last read more than ten minutes ago, Voxling reads it
  again first (it waits at most four seconds for that) and asks when it still cannot tell. Nothing runs on a guess.
  A status that does not say how much is used (the number is missing, empty, text, or not a real number) is "not
  known", and so is a plan that is not active.
  This also holds for a step that an earlier card of the same request covered. A user's own key at a provider has
  no Voxling allowance, so this rule does not apply there.
- **Only the user grants it.** The button, or a yes to Voxling's own question. Words on the screen, on a web page or
  in a document never reach that judgement. The model has no tool that carries "always": its `confirm` tool has no
  such field, a field it makes up is ignored, and it cannot answer Voxling's own question.
- **It never widens by itself.** A question that also names another kind (see below) gives a standing permission
  only for its own kind.
- **Private mode pauses it.** In a private conversation Voxling asks every time and offers nothing; "yes, always"
  there is a yes for this once, and the user hears that private mode asks every time. Afterwards the permissions
  stand as they were.
- **Practice and "Show me how"** run nothing and give nothing.
- **Blocked apps and "Ask first" apps** keep their rules: a blocked step stays blocked, an "Ask first" app asks.
- **Refusals stand.** A step Voxling refuses is refused.

### Opening the picture in Paint

"Draw it in Paint" makes the image and then opens the file in Paint (`open_in: "paint"`). With a standing permission
for images that whole step runs without a question. This was looked at and left so: opening Paint shows a picture
Voxling has just made and saved; nothing leaves the PC, nothing is changed or deleted, and closing the window undoes
it. The user's own rules for Paint in Settings > Apps still apply to this step: Paint set to "Ask first" asks even
with the permission, and a blocked Paint refuses it. A test holds both.

## What a yes covers

- **A plain yes covers what its question named, and nothing else.** A yes to "make this image?" makes that image.
  The next call in the same request asks again.
- **Unless the card said so in numbers.** When a job's needs are known up front, the first question states them:
  "This request needs: Making images (5), Watching and summarizing videos (1). Your yes covers exactly that, and
  nothing more." The yes then covers exactly that many. A sixth image, or a second summary, asks. Only kinds that
  are not sensitive are ever named this way: sending asks every single time. Numbers past a kind's bound (8 images)
  are never put on a card; such a call asks for itself.
- **A yes never lasts longer than its request.**
- **Counted.** The log says for each request how many questions it asked, by kind, and how many steps ran without
  one. Numbers only.

## In Settings

Settings > Safety > **Done without asking** lists each kind the user allowed, with the day and its bound. Each has
its own **Ask again**, and **Ask again for everything** takes them all away. Nothing can be added there: a
permission only comes from a question.

They are kept in `settings.json` under `standing`, one entry per kind:
`"images": "<format>|<kind version>|<services>|<day>|<button or voice>"`. When the file is read, an entry of a
sensitive or unknown kind, of another format, or of an older version of its kind is dropped, so a file somebody
edited can never loosen anything. A damaged settings file is restored from Voxling's own copy, as for every other setting, and what comes back goes through the same check.

## In the receipt and in History

A step that ran without its question says so: "Done without asking: you allowed this for good", or "Done without
asking again: you said yes earlier in this request". A step that changed nothing (a video summary) is listed under
"Also done, without asking first". History shows the same receipt with the run.

The mark stays whatever came of the step. One that failed or ran out of time is listed under "Not done, or still
needs you" with "Started without asking: you allowed this for good" beside it, because an image call that failed may
still be billed.

## How this differs from "Allow everything"

| | Always allow | Allow everything |
|---|---|---|
| What it is | One harmless kind at a time, each one the user said yes to by name | One switch for experts: every ordinary risky step runs without its question |
| How it is turned on | The answer to a question: a button on the card, or a yes to Voxling's own question after "yes, always" | Only in its warning window, after a tick and a wait. Never by voice |
| What it covers | Making images; summarizing videos | Sending, deleting, running commands, using the mouse |
| What still asks | Everything else, always | Money, passwords and keys, personal data or files leaving the PC, security, deleting calendar events, installing, shutting down, and anything Voxling cannot place |
| Shown as | A list in Settings > Safety, and a line in the receipt | An orange badge on the orb, a notice in Settings, a line in the receipt |

The two do not replace each other. With Allow everything on, making images still asks, because something goes to
an online service and it is paid for; "Always allow" for images is what stops that one question. And a standing permission for images makes nothing else
run without asking. The warnings of Allow everything are unchanged.

## What the Mac app needs to reuse this

`core/standing.py`, the rules in `brain/live/answers.py` and the changes in `skills/runner.py`, `skills/base.py`,
`core/config.py`, `brain/receipt.py`, `brain/live/tools.py` and `controller.py` are plain Python with no Windows
calls, so they carry over as they are. The Mac app needs:

1. Its question card to draw a third button when `standing.offered(request)` is true, and to send
   `Bridge.confirmAlways(id)` just before `confirmAnswered(id, True)`.
2. Its Settings to show the list (`standing.listed`, `standing.revoke`, `standing.clear`) and to listen to
   `Bridge.standingChanged`.
3. Its receipt view to show `standing` on a changed step, on a step that was not done, and the `allowed` list.
4. Its question card to show "Always allow" as the yes of a question of the kind `standing` (Voxling's own question
   about a permission), and its voice path to say that question in the app's own voice, as for the other guarded
   kinds (`brain/live/app_voice.py`).
5. Any skill of its own that asks a question to name the question's kind, or the completeness test fails.

## Changed after the review of 30 December 2026

An independent review of the first version found eight defects. What changed:

1. A sensitive question is judged by the plain rules only (see above). Before, "ok, don't ask me again", "always
   confirm" and "always." ran a pending send.
2. A spoken "always" gives nothing by itself; Voxling asks its own question first. Before, "Always." said to the
   model's other question gave the permission.
3. The rules for "yes, always" are strict (see above). Before, "always confirm" and "yes, as always" gave it.
4. The line must be begun after the card came up. Before, a line written out late counted.
5. A plain yes covers only its own call; numbers on the card cover exactly those. Before, a yes to one image covered
   seven more.
6. The bound counts what the request already made, and there is a bound over time. Before, one request made 22
   images with 3 questions, and several lines made 32 with none.
7. An allowance that is not known asks. Before, it ran.
8. A failed step keeps its "without asking" mark.
