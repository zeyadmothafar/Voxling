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
| `images` | Making images | **Yes**, up to 8 images in one request | `images.generate`: "Make these five images?" |
| `video_summary` | Watching and summarizing videos | **Yes**, up to 3 videos in one request | `web.video_summary`: "Watch and summarize this video?" |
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
| `unclear` | Steps Voxling cannot place | Never | A question no code gave a kind, a risk check that failed, a kind name nobody defined. |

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

To a question that is not sensitive the user can

- press **Always allow** on the question card, between "Not now" and "Allow", or
- answer in their own words: "yes, always", "always allow this", "ok, and don't ask me again", "نعم دائما",
  "sí, siempre", "oui, toujours", "ja, altijd" and the like.

Voxling then says once, in one sentence, what it will no longer ask and where to change it ("From now on Voxling makes
images without asking first. You can change this in Settings, under Safety.").

The spoken answer is judged by the same rules as a plain yes (`brain/live/answers.py`): the words that say "always"
are taken out, and what is left must be a plain yes. "Always ask me first", "not always", "yes, but always show me
first" and a question ("do you always ask?") give nothing. "Don't ask me again" with no yes beside it gives nothing
either: alone it may be an annoyed no.

**Said to a sensitive question, "always" is a yes for this once.** Voxling says so in one sentence ("That was a yes
for this once. Voxling always asks before a step like this one.") and asks again the next time. The card of a
sensitive question has no Always allow button.

## The guard rails

- **Per kind, and per service.** Allowing image generation allows nothing else. Allowed for Voxling's own service, it
  is not allowed for the user's own key at another provider: that asks, and says why.
- **Bounded.** On a standing permission one request makes at most 8 images, or summarizes at most 3 videos. More
  than that asks.
- **A subscriber's allowance.** When this month's allowance is nearly used up (90 %), Voxling asks again before a
  step that uses it.
- **Only the user grants it.** The button, or the user's own line that answers the question just asked. Words on the
  screen, on a web page or in a document never reach that judgement. The model has no tool that carries "always":
  its `confirm` tool has no such field, and a field it makes up is ignored. Voxling's own voice never counts: when
  the voice itself said such words around the question, a spoken line with them is a yes at most. A line that may
  have been begun before the question went up gives no permission either.
- **It never widens by itself.** A question that also covers another kind (see below) gives a standing permission
  only for its own kind.
- **Private mode pauses it.** In a private conversation Voxling asks every time and offers nothing; "always" there is
  a yes for this once. Afterwards the permissions stand as they were.
- **Practice and "Show me how"** run nothing and give nothing.
- **Blocked apps and "Ask first" apps** keep their rules: a blocked step stays blocked, an "Ask first" app asks.
- **Refusals stand.** A step Voxling refuses is refused.

## Fewer questions in one request

- **Once per kind.** A yes to "make these two images?" covers the images the same request still makes, up to the same
  bound (8 in all). The next request asks again: a plain yes never lasts longer than its request.
- **Asked together.** When a job is known to need five images and a video summary, the first question says so ("This
  request also needs: Watching and summarizing videos (1). Your yes covers that too."), and the summary is not asked
  about again. Only kinds that are not sensitive are ever covered this way: sending asks every single time.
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

## How this differs from "Allow everything"

| | Always allow | Allow everything |
|---|---|---|
| What it is | One harmless kind at a time, each one the user said yes to by name | One switch for experts: every ordinary risky step runs without its question |
| How it is turned on | The answer to a question: a button on the card, or "yes, always" | Only in its warning window, after a tick and a wait. Never by voice |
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
3. Its receipt view to show `standing` on a changed step and the `allowed` list.
4. Any skill of its own that asks a question to name the question's kind, or the completeness test fails.
