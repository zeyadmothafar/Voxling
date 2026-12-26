# Voxling architecture

Voxling is a voice and screen agent for Windows 10 (version 2004 or later) and
Windows 11. You say or type what you want; a model looks at your screen and a
numbered list of the controls in the window you are using, writes one command
per line, and Voxling carries each line out the moment it is complete.

It is one Python process (3.11+). There is no server and no second runtime.

```
 you ── hold Ctrl+Win and talk, or type in the panel
  │
  ▼
 voice (mic → speech-to-text)        instant commands ("scroll down") skip the model
  │                                   │
  ▼                                   ▼
 brain loop ── observe ──► screen frame + element table (#1 button "Send" …)
  │                         ▲
  │ planner model streams   │ fresh frame after every step
  ▼ one command per line    │
 safety gate ── allow / confirm / deny
  │
  ▼
 executor ── Background: UI Automation, no pointer
          ── Drive: real mouse and keyboard (SendInput)
          ── Dry-run: shows where it would act, does nothing
          ── Guide: points and draws, never acts
```

## Layout and ownership

Each file has one owner. Do not edit a file you do not own; if a contract
needs to change, say so in your report instead.

```
src/voxling/
  __init__.py  __main__.py  app.py  controller.py        lead
  workflow_control.py                                     lead (typed workflow requests)
  core/
    types.py     shared dataclasses and Protocols          lead (the contract: read it first)
    config.py    Settings, file locations                  lead
    rename.py    move Vayke/Amrak folders to Voxling, once  lead
    commands.py  the command grammar: parser, formatter    core
    keys.py      canonical key names, VK table             core
    plan.py      Command -> list[InputEvent] (pure)        core
    safety.py    the safety gate (pure, offline)           core
    instant.py   requests that need no model               core
    instant_phrases.py  their words, one table per language core
    redact.py    scrub secrets from text                   core
  win/                                                     (__init__.py: lead, stays empty)
    dpi.py capture.py input.py hooks.py shell.py           win-io
    uia.py credentials.py                                  win-uia
  voice/
    __init__.py mic.py stt.py tts.py                       voice
  brain/
    history.py memory.py prompt.py loop.py executor.py     lead
    receipt.py undo.py   what a job changed; "Undo that"   lead
    workflows.py                                           lead (saved workflows)
    providers/   model adapters and the catalogue          providers
  skills/
    base.py runner.py   the skill contract and the runner  lead
    undo.py      the undo-only steps (Recycle Bin, windows, Office copies)   lead
    files.py office.py images.py system.py apps.py media.py clipboard.py web.py command.py   one module per group
  ui/
    bridge.py theme.py                                     lead (the UI contract: read both)
    overlay.py (+ helpers it needs)                        overlay
    tray.py panel.py onboarding.py first_run.py help_window.py settings.py history.py widgets.py assets/   shell-ui
    receipt_view.py   a job's receipt, in the panel and History                   shell-ui
    workflows_page.py                                      shell-ui
tests/           each owner writes tests for their own files
```

## The live conversation

The main way to use Voxling. One realtime model (Gemini Live or OpenAI Realtime)
hears the microphone, sees the screen at about one frame a second, speaks, and
acts only by calling tools. Every other provider talks through its own chat model
in three steps behind the same `LiveBackend` (`brain/live/cascade.py`): its own
speech detector ends the user's line, a hearing part turns it into text, the
model answers (calling tools as `<call>{...}</call>` lines), and a voice speaks
each sentence as it is written. `brain/live/voice_parts.py` picks the hearing and
the voice per provider (Settings `live_engine`, `live_hear`, `live_speak`).

```
MicStream (16 kHz) -> EchoCanceller -> EchoGuard -> SpeechJudge -> GeminiLiveBackend.send_audio
screen (change-gated, <= 1 fps) ->            .send_frame
                                              .events() -> audio  -> SpeakerStream (24 kHz)
                                                                          -> EchoCanceller (reference)
                                                        -> text   -> captions
                                                        -> tool calls -> LiveSession tools
                                                                          -> Executor, SafetyGate, UI Automation
```

| Piece | File | Notes |
|---|---|---|
| Contracts | `brain/live/base.py` | `LiveBackend`, `LiveEvent`, `ToolSpec`, `LiveUsage`, `Microphone`, `Speaker`, `LiveEvents` |
| Connection | `brain/live/gemini.py` | raw WebSocket; key in a header; reconnects with a resumption handle; sliding context window so a conversation is not capped at two minutes of video |
| Any provider | `brain/live/cascade.py`, `voice_parts.py` | hear (Whisper on this PC, Groq, OpenAI, Gemini, OpenRouter, a speech server), think (the chosen chat model, text tool calls), speak (Windows voices, Groq, OpenAI, Gemini, a speech server); interruptible; `stays_on_pc` when every part runs here |
| Session | `brain/live/session.py` | pumps, states, captions, the cost guard, tool dispatch |
| Spoken words | `brain/live/spoken.py`, `ui/overlay_spoken.py` | the orb's caption: each word shows when the speaker has played it (`SpeakerStream.voice_position`) |
| Tools | `brain/live/tools.py`, `resolve.py`, `answers.py` (is a line a plain yes, a no, or a change?) | `act`, `look`, `find`, `check`, `say`, `draw`, `confirm`, `task`, `screen_job` (see The screen worker), `mode`, `skill` (see Background skills) |
| Audio | `voice/stream.py` | continuous capture and playback, barge-in flush, the echo guard |
| Echo, voice detection | `voice/echo.py` | WebRTC echo cancellation between speaker and microphone; Silero VAD in numpy ("Smart" voice detection); `make_echo_parts`, `make_detector` |
| Words or a cough | `voice/judge.py` | `SpeechJudge`: what a sound at the microphone is, before the service, the detector or the voice acts on it; `scripts/speech_judge_bench.py` measures it and fits its weights |
| Words in it or none | `brain/live/overheard.py` | `Overheard`: a sound over the voice or the work that passed for speech; only words end the answer, after anything else it goes on; `scripts/sneeze_probe.py` tries it with real Gemini Live |

Rules that keep it safe and cheap:

- The live model never sees pixel coordinates and never supplies them. It names
  a target (`@"Save button"`); `resolve.py` finds it in the UI Automation
  element table, and only falls back to a grounding model for a point when the
  table has no confident match.
- Every action still goes through `Executor` and `SafetyGate`. A step the gate
  wants confirmed is held by Voxling, not by the model: a spoken yes counts only
  if Voxling's own code saw a user transcript line meaning yes that was begun
  after the request was raised (`_said_since`; "unknown" is no yes: the voice asks
  once more). The model saying "approved" is not enough.
- For a command, an install, a payment, credentials or something private, the
  model's own question is not enough either, since text it read can word it. The
  app asks itself (`brain/live/app_voice.py`, `LiveTools._say_itself`,
  `LiveSession.say_question`): "Permission needed:", the skill's own short form
  (`Risk.spoken`) or else the card's title and reason, and "Shall I?" (not "Allow?",
  which a microphone would hear as a yes). It stops the model's voice, waits for
  the user's, and is read by a Windows voice on this PC through the conversation's own speaker, so
  the echo canceller knows it. Meanwhile the model's audio is dropped, and
  `Pending.said_at` is when the facts were heard whole: only a yes begun after it
  counts. If the line is cut off, answered too early, or the model speaks after
  it, it is said again (3 times at most). Text over `SPOKEN_MAX`, or no voice,
  leaves only the card's Allow. A no always counts.
- A conversation is billed while it is open, so the session ends itself after
  `live_silence_end_s` of silence and after `live_max_minutes` at most. Frames
  are sent only when the screen changed.
- Gemini detects speech and interruptions. The local `SpeechDetector` (or
  `SmartDetector`, Settings > Conversation > Voice detection) drives the
  interface and gates microphone audio when Strong filter is on. In speaker
  mode, `EchoCanceller` (WebRTC AEC3, Settings > Conversation > Echo
  cancellation) removes Voxling's voice from the microphone on the
  microphone's audio thread, with every block the speaker plays as its
  reference; `EchoGuard` then works on what is left, using recent output
  levels to reject delayed playback, and sends the chunks it held back while
  deciding with the one that opened it. Without the canceller (headphones,
  turned off, or a library that failed: logged once) the guard works alone,
  as before.
- Barge-in is also local: the service sends audio faster than it is spoken, so
  a finished answer can sit whole in the speaker's queue with nothing left for
  the service to interrupt. When `SpeechJudge` hears the user speak while the
  speaker still has audio, the session pauses it at once, and once there are
  words it flushes it and drops the rest of an answer still arriving until the
  service ends or interrupts that turn. (With
  no judge, or once it failed: when `EchoGuard` opens for the user's voice
  (`heard_user`), the `SpeechDetector` hears speech start, or the service
  reports activity.)
- A cough is not the user speaking. No service can be told to ignore one, so
  `SpeechJudge` holds each sound back until it knows, and silence goes out in
  its place: a cough neither cuts an answer, nor withdraws a step, nor opens a
  turn. Words go out whole, from just before they began. Over Voxling's voice a
  sound that may be the user pauses the voice (`SpeakerStream.hold`); it goes on
  from the same sample (`resume`) when it was not. While Voxling waits for the
  user, what can't be told goes on after 0.4 s, so a soft word is not lost.
- Only words end an answer. A voiced "Achoo!" sounds like a word, so `Overheard`
  keeps the paused voice until the service has written down what it heard.
  Words: flushed, as above. "Achoo!", "haha", "[coughs]", nothing at all, or
  nothing noticed for 1.2 s: the voice goes on from the same sample, the
  service's reply to the sound is neither heard nor shown, and an answer it had
  cut is finished on a note that names the last words heard and the ones that
  were not. A step or job goes on too: a call the service took back for the
  sound still runs, and answers the same call when the model makes it again
  (nothing runs twice); else its result goes as a note. "Shh" is a word, and "mhm"
  is one after a question.
- The conversation speaks the language chosen in Settings > Voice, or with
  Auto the language the user speaks (the display language only until that can
  be told). Tool results then carry `answer_in`, Voxling's notes (the screen
  notes too) a reminder, and skills with a `language` argument (the video
  summary) get it filled in. A turn in another language is cut off
  (`_watch_drift`; `_hold_audio` holds one that starts in another script) and
  its correction carries the user's question; the request check asks for the
  answer once more if the next turn does not give it.
- At the conversation's spending limit nothing more runs and Voxling asks, aloud
  and on the pill (`kind: "limit"`), whether to raise it for this conversation
  (`spending.raise_step`); a no or no answer ends it. Day and month limits end
  it and change only in Settings > Spending.
- A tool result arms one silence reminder. Model output, a new request, an
  interruption or Stop invalidates it. Mid-sentence stall checks and turn-end
  checks do not also issue reminders for the same silence.
- Esc twice ends the conversation and anything it was doing.
- Nothing stuck in Windows hangs a conversation (`brain/stall.py`). Each tool
  call has a time limit (`tools.TIME_LIMITS`: act 25 s plus its waits and
  skills, skill at least the skill's own limit, look 10 s, find and check
  20 s); past it the model gets "That step got stuck" and the tools' lock is
  free again. Audio devices open and close on a thread of their own, every
  step of ending has a limit, and the conversation shortcut leaves a
  conversation that does not finish starting or ending within 5 s behind.
  What is stuck stays on its thread; nothing on the brain loop waits for it.

### Jobs of several steps (job worker)

Settings > Conversation > "Hand multi-step jobs to a worker" (`live_job_brain`, on;
measured in `scripts/job_brain_bench.py`, see the fix log of 21 Dec 2026).
The live model keeps every tool for single steps and answers, and hands any
request of two or more steps to `task` (`prompt.BRAIN_ACT`, `tools.BRAIN_TASK`).
`task` then runs `brain/live/job_worker.py` on the Planning model (Settings >
Conversation, `job_model`: `gemini-4-hydrogen` by default, or `gemini-4-neon`,
more accurate and about twice the price a job; thinking low) instead of the
planner. It runs only when the chosen provider is Gemini, or with a Voxling key
(`LiveTools._worker_key`, `engines.worker_provider`), and never in "On this PC
only": the worker sees the request, the screen's text and every step's result,
so a Gemini key left over from an earlier choice does not turn it on. With any
other provider the planner does the job on that provider's model, and Settings
hides the worker's rows.

```
live model ── task delegate ──► JobWorker (generateContent, every skill as a function)
                                  │ each step: LiveSession.run_step ──► LiveTools.call
                                  │   (gate, questions, receipts, evidence, ledger)
                                  │ app with no skill: screen_job ──► ScreenWorker (waits for it)
                                  ▼
               parts of task's answer (willContinue): {step}…, then {result}
```

- **An `act` of several steps is handed over in code too**
  (`brain/live/hand_over.py`, `LiveTools._hand_over`). When its lines type
  something and then press something, in a window no skill covers, nothing of it
  runs: the user's own words go to `screen_job` (to `task` when they name more
  than this window, such as a file or an email), with the steps already done
  for the same request. The call answers `handed_over`, and it counts as that
  job. One plain step, a search box and Enter, Office, mail, calendars, files,
  code editors and browsers stay with `act`; so does everything when the job
  worker is off or may not run.
- The worker plans first and uses a whole-job skill when one covers the
  request (`job_worker.BRAIN_RULES`). Work inside an app no skill covers goes to
  `screen_job`, which inside the worker runs to its end and answers the step.
- A step that asks the user ("where should I save it?") pauses the job; the
  live model asks, and the answer (`task` again within `RESUME_S`) resumes the
  same job, so steps already done are not run again. A step that needs the
  user's yes ends the job "waiting", as before.
- The real steps show above the orb with either switch (they cost nothing):
  each step's own sentence, a whole-job skill's inner steps
  (`skills/progress.py`), and "Working out the next step" between steps.
- Settings > Conversation > "Say the job's real steps" (`live_job_progress`,
  off): the job also answers the `task` call in parts. Gemini Live takes several
  FunctionResponses for one NON_BLOCKING call (`willContinue`, `scheduling` on
  the response itself; checked on `gemini-4-live`, 21 Dec 2026). Each real step
  goes to the model marked "started, not finished": `WHEN_IDLE` (it may say
  it) at most every `SPOKEN_STEP_GAP_S`, after `FIRST_SPOKEN_STEP_S`, else
  `SILENT` (context only). The last part carries the result. Without a
  backend that answers in parts, progress goes as quiet context and the end
  as a note, as before.
- A `task` that comes while a worker job runs joins it (`JobWorker.add`): the
  worker reads it before its next reply (a `finish` that comes meanwhile gets a
  "not finished" answer), and one outcome covers both. While the worker plans,
  the flash-lite next-step nudge (`next_step.py`) is off.
- **Task record** (`brain/live/task_record.py`): each worker job keeps what it
  made and touched, from the steps' results: files made or changed and read
  (paths; whole-job skills always return `data.paths`), tabs, events, drafts,
  windows, steps verified or not, failures, the open question. The newest
  records go to the worker before every job, to the live model in the job's
  note, and into a fresh session's restore note. In a follow-up ("make them
  longer") the worker works from the record (`office.word_read` with the paths,
  then `office.word_rewrite`); its first search of the user's folders is held
  with the record's paths, and runs only if called again.
- **The end decides**: `JobOutcome.outcome` is verified, incomplete (some of
  it is there and what is missing is known), not_verified, failed, asking,
  waiting or stopped; the job's note starts with it. It comes from one look at
  the end (`skills/end_state.py`), not from a doubt a step left on its way:
  1. Each step's own proof (`evidence.skill_verdict`). A doubt or a failure is
     dropped when a later step of the same family did the same thing (same
     file, cells, event, tab) and read it back, or a `check` said yes after it.
  2. What is still open is read again now (`end_state.READERS`: files, windows,
     tabs, volume, brightness, playback, cells, a mail draft). A reader only
     reads; no answer leaves the doubt. `READ_S` each, `ALL_S` in all.
  3. The whole request is compared with what is there: counts ("six
     documents", files that must be on the disk) and the set of charts
     (`skills/chart_wishes.py`: how many, which kind, one series each or a
     mixed one, five languages) against the charts read from the sheet now
     (`office.charts_there`).
  4. Only a change no reader knows gets one look at the window in front
     (`LiveSession.look_for`).
  5. When the worker and the readings disagree, the decision model is asked
     whether what is there covers the request (`final_look.FinalLook.covers`).
  A worker that calls `finish` with something missing is sent back once. The
  check of whether a request is finished sees the same end state, so finished
  work gets no reminder, and `Asked.before_job` starts no second job for it.
- **Already there is done**: a call refused because this request made the same
  thing earlier returns done with `already_there`, after a look that it still
  is (`SkillRunner._charts_there`, `_repeat_done`). Something that was there
  before the request is no proof.
- **An offer is a question** (`done_claim.OFFER`): while a request waits for
  the user's choice, a sentence that says the work starts is cut off, and a
  turn with no question is corrected. No audio is held for it.
- **No "done" before the check** (Settings > Conversation, `live_done_gate`,
  on): while a worker job runs (`done_claim.RUNNING`), or after an outcome or a
  step nothing verified, `LiveSession._hold_audio` holds the live model's audio
  until its words are read. A sentence that claims nothing plays at its end (or
  after `HOLD_MAX_S`); one that claims done (`done_claim.claims_done`, five
  languages, "scheduled, saved, sent, made…" included) drops what is held and
  the rest of its turn, captions too, and the model is corrected. Gemini Live
  speaks a hand-off in the turn after the tool call and its words come about a
  second after the audio, so the first sentence after `task` or `screen_job` is
  read but not held. Off: a "done" is corrected after it was said.
- **"Done" after its own clicks rests on the screen** (`done_claim.UNSEEN`).
  After `act` or an approved `confirm`, what was sent is known and what came of
  it is not. One plain step: the window is compared with what it was before
  (`LiveTools.seen_after_act`: title, controls, picture; read on this PC, no
  model), and a change clears the state before the answer is spoken. Several
  steps, a step the user was asked about, or no change: a sentence that claims
  done waits for one look (`_look_at_claim`: read back, else the strict
  `check`; at most `CLAIM_LOOK_S`). Yes: it is played. Otherwise it is dropped
  and the model hears what the screen shows. `claim_looks` keeps the answers
  and the waits.
  `claims_stopped`, `claims_heard`, `holds_blind` and `hold_waits` count it.
- `skills/progress.py`: a skill reports `progress.step("Write 5 summaries")`;
  the runner reports every step of a whole-job skill (`STEP`) with that step's
  own sentence. Nobody listening: nothing happens.

## The screen worker

The live model is made for fast conversation: it sees a small frame about once
a second and points poorly. Precise or multi-step work inside one window
(dragging list items, shapes, sliders, dividers, a chart's title; a video's
timeline; menus that UI Automation does not list) goes to the screen worker
through the live tool `screen_job` (`op` start / status / stop). It runs as a
job beside the conversation, like `task`.

```
screen_job start ──► ScreenWorker (brain/screen_worker.py)
   loop: Shot (full-resolution picture of the window in front + its accessible controls)
         ──► quick step (brain/fast_press.py): the decision model names the next control, if it is sure
         ──► else computer-use model (brain/computer_use.py) ──► actions
         ──► Hand / control ──► Executor (gate, kill switch, mode) ──► new Shot, what changed
   finish ──► done-check (before vs now, the decision model, then the check model) ──► [Voxling] note
```

- **The quick step.** The computer-use model takes 3 to 6 seconds a step, most
  of a job's time. Before it is asked, the decision model (see below) gets the
  same picture, controls, job and steps so far, and answers which control to
  press next, or "none of these", in one pass of about half a second. The press is
  made only at P >= 0.90 (`fast_press.SURE_AT`), on a control with exactly one
  press (invoke, select, toggle or expand), and through the same gate. The
  computer-use model takes the step when the answer is unsure, "none of these",
  an error or later than 1.5 seconds; for typing, dragging, scrolling and keys;
  when several controls have that name; for buttons that agree, order, send, pay,
  sign in, share, call, reset or clear, and the "OK" of a question; and right after a quick
  press that did not do what that control does. The same press is never made
  twice from the same window, and a control that did nothing is not pressed by
  it again. After eight quick steps in a row the computer-use model has a look.
  It works only with the decision model its thresholds were measured with
  (`gemini-decision-2`), and not in "On this PC only".

- **Model.** `computer_use.make_client`: Google's Interactions API with the
  `computer_use` tool (`environment: desktop`, Gemini 4 models take it
  directly) for a Gemini key, always `GEMINI_MODEL` with little thinking,
  whatever model the user picked for planning (`worker_model` overrides it);
  OpenAI's Responses API with the `computer` tool
  (`gpt-6.2-sol`) for an OpenAI key; otherwise the planner model asked for JSON
  actions. Each request is stateless: the
  job, a text history of steps and what each changed, the controls, and the
  newest picture (plus a zoom when asked), so steps stay the same size and cost.
- **Accessibility first.** The model gets the window's controls with their
  values and can call `control` (UI Automation patterns: RangeValue/Value,
  SelectionItem, ExpandCollapse, Invoke, Toggle and Transform move/resize,
  `win/uia.py` actions `move_to` and `resize`). The gate judges each one as the
  click or typing it stands for.
- **A hand.** A drag is a press, a glide in small steps with short pauses that
  slows near the end, a look part-way (nothing following the pointer is
  reported), then the release. Each press, move and release is one executor
  command, so the safety gate, Esc twice, "your input wins" and the front
  window check apply to every one. In "In the background" the user is asked
  once for the whole job (`drive_fallback`). The button is always let go when
  the job ends, fails or is stopped.
- **One yes for one action** (`core/consent.py`). The model's own question, the
  gate's, the app's "Delete event?" dialog and a retry of the same deletion are
  one question, which names what goes. A yes lasts two minutes and covers that
  kind of step on that thing only: another thing, sending, paying, or a dialog
  that names another risk or another amount asks again. "Ask first" in Settings
  > Apps still asks every step. The time the user takes to answer is not the
  job's.
- **An error is not proof.** An app can raise an error for a press that worked.
  `ActionResult.sent` tells that apart from a press that was refused (disabled, no
  access, gone). After one, nothing is pressed again before the result was read:
  the screen worker compares the window, the calendar skills read the calendar. A
  deletion a skill handed over with Delete already pressed (`consent.Yes.pressed`)
  is settled by the skill's own look when the screen job finds no such event.
- **Leaving a wrong state.** After each step the controls that came up are told
  to the model and listed first. A text box that a second click opened on a
  thing's name is left with Escape and its name checked; nothing is typed or
  pressed into it. Later steps of one reply are only done while the screen is
  the one they were planned on. After a pause and "continue" the job takes a new
  picture first.
- **Honest results.** After every action the model is told what changed in
  the window (or that nothing did). A finish with success is checked against
  the screen; only "yes" is reported as done. The decision model is asked first
  and its yes counts at 0.97; anything else is the check model's to say. When
  the quick step is what called the job finished, only the check model's yes
  ends it. Five turns in a row that change
  nothing end the job as not done. The live model reports only from the final
  note. Progress lines go to the live model as quiet context.
- Practice and "Show me how" refuse screen jobs. Esc twice, the user taking
  over the mouse, or `op stop` cancel it.

## The screen benchmark

`python -m voxling.bench --agent live|worker|live+worker` (package `voxling/bench`)
runs everyday screen tasks (reorder a list by dragging, a slider, a shape on a
canvas, a form, a splitter, a drawn menu, a chart title, a video timeline) on
throwaway Qt windows on a hidden desktop (`CreateDesktopW`; never shown, never
touched by the real mouse). Screenshots come from `PrintWindow`, and the hand's
press / move / release stream is posted as window messages that the apps turn
back into Qt events (`bench/apps.py`, `MessageAdapter`). Each app writes its
state to a file, so pass or fail never depends on what Voxling claims. Background
skills are off during a run. The live agents cost money on the saved key.

`--tasks calendar,press` runs the windows made for pressing (`bench/press_apps.py`):
a calendar, a settings window with pages, a list of reports with nearly the same
names, a storage dialog with a risky button beside a harmless one, a letter that
asks to be saved, and jobs that cannot be done there, which pass when nothing was
changed and Voxling says so. Each row lists who chose every step and which presses
were wrong; `--no-quick` leaves every step to the computer-use model.
`python -m voxling.bench.press_check` asks the decision model alone about 170
labelled window states (`bench/press_cases.py`) and prints how often it is right
at each threshold: run it before changing the thresholds, the wording or the model.

## Speed

- **First reply.** When a request gets no answer, the live session asks for
  one once: as soon as the service ends its turn with nothing in it, or after
  3 seconds without a sign of an answer (6 on an engine without
  `quick_replies`, such as a chat model on this PC). When that gets nothing
  either, Voxling carries on without the voice (`brain/live/silent.py`). The
  decision model says what the words were. Work goes to the job worker through
  the same `task` tool, checks and questions as any job. A question gets a
  short written answer above the orb. Words not meant for Voxling start
  nothing. `OwnJob` keeps a voice that wakes up late from doing the same again.
  A job's end that the voice does not tell is shown above the orb too.
  With "Keep stalled jobs moving" off, in Show me how and at a spending limit
  the user is warned instead, after up to 12 more seconds, and Voxling listens.
  Speech without a transcript or response gets a local notice. The session
  duration limit still applies. Stop logs include the reason, elapsed and idle
  times and activity flags.

- **Screen summary.** At the start of a conversation and whenever another
  window comes to the front, the live session sends the model a short list of
  the window's controls with refs (`e7`) as quiet context (`clientContent` with
  `turnComplete: false`, only while the model is not answering), so it can act
  without calling `look` first. Dynamic summaries wait for the model turn and
  local playback to finish. Their refs are bound after the socket write.
  Password fields show as "(password)".
- **Settle on Windows' signals.** `win/events.py` (`ChangeWatcher`, its own
  daemon thread with out-of-context WinEvent hooks) ends a settle wait about
  120 ms after the target app stops raising show/hide/name/value/focus events;
  small-frame comparison is the fallback, and opening an app is judged by
  frames only.
- **Reuse.** The element table is reused while the window and the screen are
  unchanged; any line that acts clears it. Screenshot and table are read in
  parallel.
- **Planner speed.** `settings.planner_speed` (fast | balanced | careful) picks
  the planner's model and effort (`providers.planner_profile`). On the fast
  model, the main model takes over at the first sign of trouble; a 429 or 5xx
  before any text retries once on the other model of the same service.

## Decision models

Quick questions with a fixed set of answers ("is this step done?", "which of
these controls did the user mean?") go to a decision model: it scores every
option in one pass and writes no text, so it is faster and cheaper than asking
a chat model. `brain/decide.py` has the backends, chosen by `settings.decider`:

| Value | Backend | Needs |
|---|---|---|
| `auto` | Google when Gemini is the chosen provider and its key is saved, else the chat model | |
| `google` | Google Decisions API (`gemini-decision-2`) | Gemini key |
| `openai` | OpenAI Decisions API (`gpt-6-luna`) | OpenAI key |
| `cloudflare` | Cloudflare Workers AI, Clef (`clef-flash`) | account ID, Cloudflare key |
| `openrouter` | OpenRouter's Decisions API | OpenRouter key |
| `ollama` | Clef on this PC through Ollama | `ollama pull clef-flash` |
| `generative` | the fast chat model, asked for one line | |

The live `check` tool, request completion checks and control selection use
the configured decision model. `check` asks it first (`brain/live/judge.py`):
both pictures (before and now) at high resolution with the text read
exactly; its yes counts at 0.97 for a "done" check (0.90 otherwise) and only
when the edited box's text read back agrees, its no at P(no) 0.90; anything
else goes to the vision chat model as a second opinion, and both unsure is
"unsure". `python -m voxling.bench.done_check` measures it on a labelled set
of synthetic windows (`--order worker`: the screen worker's own last check). The resolver prefers exact accessible labels,
then considers up to six similar controls. A choice among weak matches must
reach 0.85 confidence. Target decisions get two seconds and the fallback
visual lookup gets 4.5 seconds. A timeout requests fresh controls. Live
`look(wait_for=...)` checks for a named control as the page loads, up to
2.5 seconds between the initial observation and the last retry.

## Threads

| Thread | Runs | Owner |
|---|---|---|
| UI | Qt event loop, all widgets | app.py |
| Brain | one asyncio loop: planner streaming, the task loop | controller.py |
| Hooks | Win32 message pump for the low-level keyboard and mouse hooks | win/hooks.py |
| UIA | a COM apartment for UI Automation | win/uia.py |
| Audio | PortAudio callbacks, speech playback | voice/ |
| Glass | one worker per glass window: grabs the screen under it and renders the backdrop | ui/glass.py |
| Watchdog | pings the brain loop every 2 s; after 8 s without an answer logs every thread's stack (code locations only), once per stall | brain/stall.py |

Rules:

- Widgets are touched only on the UI thread. Everything else reaches the UI by
  emitting a `Bridge` signal (safe from any thread).
- The hook callbacks do almost nothing: read the struct, update a few fields,
  call the callback, return. Windows silently removes a low-level hook whose
  callback is slow, and the hook is the kill switch.
- `ElementsBackend`, `CaptureBackend`, `ShellBackend` and `InputBackend`
  methods are blocking and callable from any thread. The brain calls them
  through `loop.run_in_executor`.

## The command grammar (authoritative)

One command per line. Coordinates are frame pixels of the newest screenshot
(or 0..1000 on both axes for models that work that way; `commands.to_frame_px`
converts). `#N` is an element number from the element table.

```
click X Y [left|right|middle] [xN]      click #N [right|middle] [xN]
double X Y                              double #N
move X Y                                move #N
drag X1 Y1 X2 Y2
scroll X Y DX DY                        scroll #N DX DY          scroll DX DY   (at the pointer)
type "text"                             type #N "text"
paste "text"                            paste #N "text"
press KEY[+KEY...]                      e.g. press enter, press ctrl+shift+t
hold KEY          release KEY           hold mouse [button]      release mouse [button]
focus #N
wait MS
open "app name, folder, file path or URL"
say "short message to the user"
ask "a question; ends the turn and waits for the user's answer"
done "one-sentence summary; ends the task"
point X Y ["label"]     point #N ["label"]                       (overlay only)
circle X Y R            arrow X1 Y1 X2 Y2
highlight X Y W H       highlight #N        clear
do skill.name {"arg": "value"}          a background skill, JSON arguments (see Background skills)
```

- Scroll amounts are wheel notches. `DY > 0` scrolls down, `DX > 0` right.
- Key names are canonical lower case: `ctrl shift alt win`, `enter tab escape
  space backspace delete insert home end pageup pagedown up down left right`,
  `f1..f24`, letters, digits, punctuation, `printscreen`, `volumeup` ….
  Aliases are accepted and normalised: `control`, `cmd`/`super`/`meta`/`windows`
  → `win`, `option` → `alt`, `return` → `enter`, `esc` → `escape`, `del` →
  `delete`, `pgup`/`pgdn`.
- `press #N` is accepted as an alias of `click #N`. `key` is an alias of `press`.
- The parser is forgiving about what models add: leading bullets or numbering,
  surrounding backticks, commas between numbers, smart quotes, single quotes,
  a trailing `# comment`. Blank lines and code-fence lines are noise, not errors.
- Strings use double quotes with `\"`, `\\`, `\n`, `\t` escapes.
  In `type` and `paste`, a tab presses Tab and a new line presses Enter.
- `paste` puts its text on the clipboard (kept out of the clipboard history),
  presses Ctrl+V, and puts the previous clipboard text back a moment later
  unless something else was copied meanwhile. It is a `type` command
  underneath (`Command.verb == "type"`, `keys == PASTE_KEYS`, see
  `commands.is_paste`), so every rule for typing applies to it unchanged: the
  safety gate, confirmations, the modes, the Background fallback to the
  keyboard, the kill switch and the foreground check. It is for blocks of
  text, such as a tab-separated table pasted into a spreadsheet in one step.

## Background skills

Many jobs have a direct way that is faster and surer than driving the screen:
Office through COM, files through the file system, settings through Windows
APIs. A **skill** is one such job ("fill a new Excel sheet with these rows"
is one call, and the filled sheet appears). Skills never run code the model
wrote, except the command skill, which shows the exact command and follows the
user's command policy.

```
live model ── skill {name, args} ──┐
planner ──── do name {json} ─► Executor (gate lets do through)
                                   ▼
                       SkillRunner (skills/runner.py)
        check args ─► mode ─► skill.risk(args) ─► ask? ─► skill.run(args) with a timeout
```

A call is judged by the user's rules (Settings > Apps, `core/access.py`) for the
program it really works in, not for its words: `skills/app_rules.py` finds the
window, shortcut, file type or browser in the skill's `prepare` step, and the
skill checks again as it acts, since the window in front can change while a
question is open.

**The contract** (`skills/base.py`). A skill has a `name` (`group.action`,
the group one of `GROUPS`: files, office, system, apps, media, clipboard, web,
command), a one-line `summary` for the model, `params` (JSON Schema),
`risk(args, ctx) -> Risk`, `describe(args) -> str` and
`async run(args, ctx) -> SkillResult`. Most are `FunctionSkill`s. Each module
under `skills/` registers its skills on import; `load_all()` imports them all
once (the controller does it off the brain loop at start), and a module that
fails to load is logged and left out. `SkillContext` carries the settings, the
secret store, the mode, the events and `resolve_path` (`~`, known folders,
relative to Documents).

**Risk levels.** `risk` is pure and fast: `safe` runs, `confirm` needs the
user's yes (with a plain reason and a kind: system, delete, send, files,
command, network, install, privacy), `deny` never runs (with the reason).
Deleting, sending, paying, security and network changes, installing, commands
and system folders are never `safe`.

**The runner** (`SkillRunner.call(name, args, mode=, confirm=)`), the same
for both paths:

1. Background skills turned off (`settings.skills_enabled`), an unknown skill,
   or arguments that do not fit `params` (a small JSON Schema checker: type,
   properties, required, unknown keys, enum, minimum/maximum, min/maxLength,
   items, min/maxItems) are refused with a plain error the model can fix.
2. **Show me how** refuses and tells the model to explain how the user can do
   it. **Practice** returns `describe(args)` (and whether it would ask or be
   refused) and runs nothing. An unknown mode never runs.
   A web address in the arguments is checked too (`core/addresses.py`): the
   runner's `trail` keeps what was read in the conversation and the addresses that
   results held, and an address that carries text and that neither the user nor a
   result gave becomes a `confirm` of kind `privacy`.
3. `deny` refuses with the reason. `confirm` calls the caller's `confirm`
   with the executor's request shape (`kind` = the risk kind, `title` =
   `describe(args)`, `detail` = the reason) and runs only on a yes; no answer
   within the confirmation timeout is a no. **Ask before risky actions** off
   skips the question only for the kinds `files` and `system`; delete, send,
   command, install, network and privacy always ask.
4. `run` with a timeout (60 s by default, 120 s for Office and 180 s for
   image generation). A skill may set `timeout_s`.
   Every exception becomes a plain failed result; nothing is raised into the
   event loop except cancellation (Esc twice, the conversation ending).
5. It returns `SkillResult.for_model()` plus `skill`, `risk` and `status`
   (done, practice, invalid, unknown, off, refused, denied, declined, timeout,
   failed), and logs one INFO line: the skill, its risk level, the time, ok or
   why not. Never the arguments or the result.

**How each path reaches skills.**

- File skills can prepare their arguments off the event loop before the risk
  check. A bare filename resolves against the foreground Explorer folder
  first. `files.find` with `scope=current_folder` uses only the active tab and
  accepts a list of `extensions`. The risk check and action use the same path.
  For `office.ppt_read` with `show=true`, the runner validates the deck,
  calls `files.open` once and checks the presentation window before reading.
  The request tracker also recognizes common spoken requests to open a deck
  if the model leaves out the flag. Later pages reuse the same open result.
- A `DraftTracker` belongs to one user request and is shared with delegated
  work. It stores hashes of drafts already opened. A retry with the same
  content returns the previous outcome without another compose window.
  After a document read, a draft needs a body or an attachment. Only one
  summary without recipients or attachments can open per read, even if the
  model rephrases it. A new request resets this limit. An uncertain display
  outcome blocks automatic retries until the user gives new input.
- `web.calendar` uses Qt's time-zone database to convert the requested local
  date and time to UTC. It rejects skipped and ambiguous times. Creation
  opens a Google Calendar template with explicit start and end zones. Edits
  open the requested day. Both require further interaction to save. The live
  tool checks labelled time fields before Save and can ask the decision model
  about an unreadable start field. A mismatched time blocks that action.
  An event that is there already is deleted, moved or renamed by
  `office.calendar_event` (`skills/google_calendar.py`), on Google Calendar's
  page through UI Automation.
- `office.calendar_event` makes a new event through a link that opens a filled
  form, and saves the form only when its title, day and start time were each
  read and are right (`skills/event_form.py`: `read`, `Form.judge`). In the
  Teams app it notes first which forms are open and which events of that name
  the calendar shows (`before`), puts a wrong day right in the new form, and
  after Save looks on the calendar. An event that surely is the new one and is
  on another day is moved (`calendar_change.move_new`). Google Calendar's page
  is read and saved in the same way (`google_calendar.make`); with guests the
  runner asks first. `calendar_check.remember` keeps the event made last, and
  `same_event` fills a call for "the same event" from it.
  What is remembered between calls (the event made, a Delete that was pressed,
  the open question, a yes handed over) names its calendar and counts for that
  one only. `calendar_change.settle_action` refuses a deletion or a change when
  the user's newest line plainly asks for a new event (`skills/event_words.py`).

- *Live conversation:* one tool `skill {name, args}`, `name` an enum of the
  registered skills and `args` the arguments as JSON text (the Gemini schema
  form wants every object's properties spelled out; the handler also takes an
  object). The system instruction lists the catalogue (`runner.catalogue`:
  grouped by `GROUPS`, `name(args; ? optional): summary`, tightened to stay
  under 6 KB) and the rule: prefer a skill to the screen whenever one fits;
  `act` for everything else; never the Run dialog, Command Prompt or
  PowerShell windows; anything else a command would do goes through the
  command skill. A `confirm` risk is parked exactly like a risky `act` line:
  `skill` returns `needs_confirmation` at once, the pill shows, and the call
  runs only after a click, a yes Voxling's own transcript heard after asking (for
  the guarded kinds: after the app's own words, see above), or `confirm` once such
  a yes was heard. A new acting call while the question
  is open and the user has not spoken returns "still waiting"; Esc twice,
  moving on or the timeout make it a no.
- *Typed and hold-to-talk (planner):* the line `do skill.name {json}`
  (`commands.skill_call` / `skill_command`). The gate lets `do` through; the
  executor hands it to the runner with `events.confirm` (the pill) as the way
  to ask. The planner prompt lists the same catalogue and preference. A skill's
  result goes into the next turn's progress lines (`result: {...}`), and a job
  done by skills alone is not checked against the screen (it may not show it).
- A `do` line inside a live `act` call runs through the same runner.

**The command policy** (`settings.command_policy`, Settings > Safety >
Background skills > Commands): `ask` (default) shows every command and waits
for a yes; `quiet` lets commands the command skill marks read-only run without
asking, and everything else still asks. The command skill reads it in its
`risk`. An unknown value is read as `ask`.

## The files the user would miss

`settings.json`, `connections.json` (roaming folder), `workflows.json` and `voxling-memory.json` (data folder) are
loaded and saved only through `core/safe_file.py`. Beside each one: `<name>.bak`, always equal to the file as last
read or saved, and `<name>.damaged-<time>`, a file that could not be read (kept, never used again). Rules:

- "Missing" is a first run or the user's own deletion: the copy is not used.
- Never save over a file that was not read: `save` sets a damaged one aside first and raises `NotRead` for one that
  was locked when it was loaded and holds something else.
- What reads, changes and writes back (workflows, memory) must refuse while the file is locked.
- Deleting personal data means `safe_file.delete` (the file and everything beside it).
- `app._tell_saved_files` turns what was found into one notice; `listen` hears about anything later.

## Workflows

A **workflow** is something Voxling did, kept under a name and run again on request
("save that as my morning routine", later "start my morning routine" or
"شغّل روتين الصباح"). `brain/workflows.py` has the model, the store, the phrases
and the runner; `workflow_control.py` handles typed and hold-to-talk requests;
`brain/live/workflow_tool.py` is the live model's `workflow` tool;
`ui/workflows_page.py` is Settings > Workflows.

- **Steps.** An ordered list (at most 30), each a *request* in plain words or a
  *skill call* with its arguments, optionally waiting for an app connection
  (`only_if: "connected:todoist"`). `{date}`, `{time}`, `{weekday}` … are filled
  from the clock; any other `{name}` is a value given when it runs ("run report
  with file budget.xlsx") or the workflow's default.
- **Storage.** `workflows.json` in the data folder. Every text passes
  `core.redact` (a step that holds a key or password is refused, never kept),
  steps are short, and arguments named like secrets are refused. Screen
  contents are never saved: a job that clicked or typed is kept as the user's
  request(s); only a job done entirely by skill calls is kept as those calls.
- **Making one.** "save that as …" after a job that finished (typed, spoken or
  in a conversation), "make a workflow called X that opens Excel, then …",
  History's "Save as workflow" (opens the editor), a starter template, or
  the editor. Phrases match in English, Arabic, Spanish, French and Dutch;
  "save this as PDF" and the like stay ordinary requests. In Practice nothing
  is saved.
- **Running one.** `WorkflowRun` hands each step to `Brain.run` as a new
  request (a skill call as its `do` line), so the planner, the safety gate,
  per-app permissions and every confirmation apply. While a step runs,
  `workflows.STEP_VIEW` routes the brain's task views to the workflow's own
  view (the panel lists the workflow's steps; the orb says "Step 2 of 4") and
  the step keeps no history entry: the workflow writes one, with a row per
  step and an end state from `history.END_STATES`. A failed step stops the run
  and says which step and why; typed runs ask on the question pill ("Go on")
  whether to continue, the live tool tells the model to ask and to call
  `op run` with `from_step`. Esc twice stops it, also between steps. Practice
  rehearses every step. A live run needs a line from the user in the last
  three minutes: workflows never run unattended or on a schedule.
- **Export and import.** A file (`format: voxling-workflow`) with a checksum. An
  import is refused when the checksum does not match, a field is unknown, a
  step is neither a request nor a skill call, a skill's arguments do not fit
  its parameters, or anything looks like a key. There is no field that could
  skip a confirmation.

## Modes

| Mode | What the executor does | Pointer |
|---|---|---|
| `dry-run` | Plans every event, shows the companion at the target, posts nothing. | untouched |
| `background` | Acts through UI Automation on `#N` elements (invoke, toggle, select, expand, set value, focus). A coordinate click is resolved to the element under that point. Anything that truly needs the pointer or keyboard returns `needs_drive`. | never moves |
| `drive` | Real mouse and keyboard through `SendInput`, like a person. | moves |
| `guide` | Only `point`, `circle`, `arrow`, `highlight`, `clear`, `say`, `ask`, `done`. Every acting verb is refused. | never moves |

When a Background step returns `needs_drive`, the executor follows
`settings.drive_fallback`: ask the user (a confirm pill of kind `drive`),
switch silently, or fail the step. A yes to that question covers that one
step only; only the standing setting `drive_fallback == "always"` covers more.

The executor re-reads the mode after every confirmation and before posting:
switching to `dry-run` (or `guide`) mid-task means nothing further is posted
for real, including a step that was already approved or a live conversation's
delegated job.

## Safety rules every module keeps

1. **Esc twice within one second stops everything**, in every mode, and
   releases any held keys and buttons. It must keep working while a model call
   or an action is in flight. It also cancels what is still starting: a
   conversation that is connecting and a recording that is being transcribed;
   nothing that finishes afterwards may start a task.
2. **Your input wins.** In Drive and Dry-run, real mouse or keyboard input
   from the user (not Voxling's own tagged events) stops the current task.
   **No real input without the hooks:** if the input monitor (the kill switch)
   is missing or dead, no mouse or keyboard event is posted; UI Automation
   actions may still run. **No input into the wrong window:** right before
   posting, the target window (or its own dialog) must be in front; if it
   cannot be brought forward, nothing is posted.
3. **Password fields are never read.** `Element.secure` elements carry no
   value, their descendants are not listed, and Voxling never types into them
   without an explicit confirmation. A field is secure when UI Automation
   says it is a password box, or when it is a text box whose name, help text
   or automation id says password, PIN, code, card number or key (English,
   Arabic, Spanish, French, Dutch; `uia.secret_field`). **No picture shows
   one:** every picture of the screen comes from `scoped.ScopedCapture`,
   which paints the secure fields of the window in front, the Windows
   credential and sign-in prompts, and an elevated window in front over
   before encoding (`win/secret_mask.py`). When the window in front cannot be
   read for them, its picture is read on this PC with Windows OCR instead
   (`win/secret_ocr.py`, every installed script): masking dots and a band
   beside and under any password, PIN, code or card label are painted over,
   and the rest goes out. Only when that cannot run (no OCR for a script the
   user reads, too slow, a sign-in page) no picture is taken
   (`SecretsUnknown`): Live skips the
   frame, a typed request or a Live tool waits up to 3 s and then stops with
   a message, the screen summary waits for the next beat and the settle after
   an action goes on by time. A slow window (VS Code takes 0.4-0.9 s) is not
   skipped for good: its read goes on and serves the next picture, and a
   window read before is waited for longer (up to 2.5 s). The camera has no
   controls and is sent as it is.
4. **Confirm what cannot be undone**: sending, deleting, paying, entering
   credentials, system changes. An unanswered confirmation is a "no". One
   approval covers one step. **`done` is checked against the screen**; if a
   second check still says not done, the task ends as failed, not as success.
5. **Elevated windows are refused** with a clear message, not half-driven.
6. **Keys stay in Windows Credential Manager.** Never in settings, logs, run
   history, error messages or process command lines.
7. **No telemetry.** Screens and voice go only to the AI service doing the
   work: the service holding the conversation (Gemini Live, OpenAI Realtime, or
   the picked provider with the hearing and voice chosen for it), the picked
   provider for typed and hold-to-talk requests, and the service `voice/stt.py`
   picks for a hold-to-talk recording. With a local model selected, a
   conversation's automatic parts never go online: Whisper or a speech server on
   this PC hears, Windows voices speak. The short memory
   of earlier requests belongs to one provider and is cleared when the provider
   or its address changes. The separate persistent profile in `brain/memory.py`
   is stored in Local AppData, excluded from Git and retrieved locally.
   With `memory_cloud` (on by default) the model in use gets the notes. With it
   off, only a model on this PC does, for typed requests and for a conversation
   through that model (`LiveTools.memory_spec`). It is
   never told at the start what was asked in earlier conversations (a request in
   its instruction was once done again), only that they are saved: the live model
   looks them up with `recall` (words or a day, each request beside its own
   answer) when the user refers to one, and a typed request that does gets the
   matches, marked as over. The live model also gets `remember` (saves a note only when
   most of its words come from the user's own lines in this conversation).
   With it off, only loopback planners receive saved notes. Clear history invalidates buffered live transcripts.
   Image generation uses a separate network confirmation per request.
8. **Voxling's own windows are never targets** and are never in Voxling's own
   pictures: each grab (`voxling.win.capture.ScreenCapture._grab_raw`) runs inside
   `own_windows_hidden()`, which sets `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`
   on the windows that are showing for the length of that grab only. The user's
   own screenshots and screen sharing do show them, unless "Let screenshots show
   Voxling" (Settings > General) is off: then every window is excluded all the time.
   The GPU capture paths (`win/gpu_capture.py`: Windows Graphics Capture, DXGI
   Desktop Duplication) hand over pictures the compositor already made, so a grab
   there takes only one composed after the windows were left out
   (`_OwnWindowsHidden.fresh_after`), waiting up to `FRESH_WAIT_MS`, and goes
   through GDI when none comes. The compositor still applies the exclusion a frame
   or two late (a frame it was already making shows the windows), while GDI applies
   it at once, so where the windows were (`_OwnWindowsHidden.rects_in`, plus
   `OWN_PAD` for shadows) the GPU picture is copied again through GDI before the
   windows are shown again (`ScreenCapture._cover_with_gdi`); if GDI cannot, the
   whole grab is GDI. Every backend's pixels go through the same masking
   (`encode_frame` / `image_bgrx`) before anything is encoded.
   The glass is then made from the screen around each window (`glass.ambient_behind`).
   Windows refuses that call (error 8) for a see-through window drawn through
   `UpdateLayeredWindow`, which is Qt's default for translucent widgets. So
   `voxling.ui.prepare_qt()` sets `QT_WIDGETS_RHI=1` before the `QApplication`
   exists; widgets are then composed on the GPU and the call succeeds. Any new
   entry point that shows a window must call `prepare_qt()` first.

## Public APIs between modules

Signatures other modules rely on. Keep them exactly.

### core (owner: core)

```python
# commands.py
def parse_line(line: str) -> Command                      # raises CommandError
def is_noise(line: str) -> bool                           # blank, code fence, prose marker
def format_command(cmd: Command) -> str                   # canonical text
def describe(cmd: Command, element: Element | None = None) -> str   # 'Click "Send"', 'Press Ctrl+T'
def to_frame_px(cmd: Command, space: str, frame_w: int, frame_h: int) -> Command   # "norm1000" -> px
class LineBuffer:                                         # streaming text -> complete lines
    def feed(self, delta: str) -> list[str]
    def flush(self) -> list[str]
GRAMMAR_HELP: str                                         # the grammar block for the planner prompt

# keys.py
MODIFIERS: tuple[str, ...]                                # ("ctrl", "shift", "alt", "win")
VK: dict[str, int]                                        # canonical name -> virtual-key code
EXTENDED_KEYS: frozenset[str]
def canonical(key: str) -> str                            # raises CommandError for unknown keys
def parse_combo(text: str) -> tuple[str, ...]             # "Ctrl+Shift+T" -> ("ctrl", "shift", "t")
def display_combo(keys: Sequence[str]) -> str             # ("ctrl", "t") -> "Ctrl+T"

# plan.py
def target_point(cmd: Command, frame: Frame | None, table: ElementTable | None) -> tuple[int, int] | None  # screen px
def plan_events(cmd: Command, frame: Frame | None, table: ElementTable | None,
                *, cursor: tuple[int, int] | None = None) -> list[InputEvent]   # raises CommandError

# safety.py
class SafetyGate:
    def __init__(self, confirmations: bool = True): ...
    def check(self, cmd: Command, *, mode: str, element: Element | None = None,
              window: WindowInfo | None = None, recent_text: str = "") -> Verdict

# instant.py
class InstantState: ...                                   # remembers the last scroll for "again"
def match_instant(text: str, state: InstantState | None = None, *, language: str | None = None
                  ) -> list[str] | None                    # command lines; every language at once
def describe_instant(line: str) -> str | None             # the step text, marked for translation
# instant_phrases.py: one Language table per language (en, ar, es, fr, nl)

# redact.py
def remember_secret(value: str) -> None
def scrub(text: str) -> str
```

### win (owners: win-io, win-uia)

```python
# dpi.py
def ensure_dpi_aware() -> None                            # per-monitor v2, idempotent

# capture.py
class ScreenCapture:                                      # implements CaptureBackend
    def displays(self) -> list[Display]
    def cursor_pos(self) -> tuple[int, int]
    def display_at(self, sx: int, sy: int) -> Display
    def grab(self, display=None, *, max_edge=1280, quality=70) -> Frame
    def grab_image(self, display=None, *, keep=None, blank=None) -> Frame  # Frame.image: full-res PIL, masked
    def wait_change(self, area, since, timeout_s) -> bool | None  # None: this backend cannot tell
def set_capture_backend(name: str) -> None                # "auto" | "wgc" | "dxgi" | "gdi"

# input.py
OUR_TAG: int                                              # dwExtraInfo marker on every injected event
class SendInputBackend:                                   # implements InputBackend
    name = "sendinput"

# hooks.py
class InputMonitor:
    def __init__(self, *, on_escape_twice, on_user_input, on_talk_down, on_talk_up,
                 on_panel=None, talk_hotkey="ctrl+win", panel_hotkey="ctrl+alt+space",
                 pointer_tolerance_px=6): ...
    def start(self) -> None
    def stop(self) -> None
    def healthy(self) -> bool
    def set_hotkeys(self, talk_hotkey: str, panel_hotkey: str) -> None
    def held_modifiers(self) -> frozenset[str]            # modifiers the user is physically holding
    error: str                                            # "" or why the hooks are not running

# shell.py
class WindowsShell:                                       # implements ShellBackend
    def exclude_from_capture(self, hwnd: int) -> bool
    def is_elevated(self) -> bool                         # is Voxling itself elevated

# uia.py
class UIAElements:                                        # implements ElementsBackend
    def close(self) -> None

# credentials.py
class CredentialStore:                                    # implements SecretStore (Credential Manager)
class MemorySecretStore:                                  # dict-backed, for tests
```

### voice (owner: voice)

```python
from voxling.voice import make_stt, make_tts, list_voices, MicRecorder
def make_stt(spec: str, settings: Settings, secrets: SecretStore) -> STT | None    # None = no usable STT
def stt_status(settings: Settings, secrets: SecretStore) -> tuple[bool, str]       # (usable, one sentence)
# spec (Settings.stt): auto | openai|groq|gemini|openrouter|openai-compatible[:<model>] | local[:<size>] | off
# auto: the planner's own key if it can transcribe, else a saved OpenAI, Groq, Gemini or OpenRouter key, else Whisper here
def make_tts(settings: Settings, secrets: SecretStore) -> TTS                      # a silent TTS when off
def list_voices() -> list[tuple[str, str]]                                         # (id, display name)
class MicRecorder:                                                                 # implements Recorder
    @staticmethod
    def available() -> tuple[bool, str]
```

### brain.providers (owner: providers)

```python
from voxling.brain.providers import make_provider, fast_spec_for, CATALOG, info, list_models, FakeProvider
def make_provider(spec: str, settings: Settings, secrets: SecretStore) -> Provider   # raises ProviderError
def fast_spec_for(spec: str, settings: Settings) -> str                              # the quick-check model
CATALOG: tuple[ProviderInfo, ...]
def info(vendor: str) -> ProviderInfo | None
async def list_models(vendor: str, settings: Settings, secrets: SecretStore, key: str = "") -> list[str]
class FakeProvider:                                       # "demo:" / "fake:" scripted, offline, no key
```

### ui (owners: overlay, shell-ui)

```python
from voxling.ui.overlay import Overlay
class Overlay(QObject):
    def __init__(self, ctx: AppContext): ...
    def start(self) -> None                               # create the per-display overlay windows
    def stop(self) -> None

from voxling.ui.tray import Tray
class Tray(QObject):
    def __init__(self, ctx: AppContext): ...
    def start(self) -> None                               # tray icon, menu, panel, windows on demand
```

Everything the UI shows or asks for goes through `ui/bridge.py`.

## Code rules

- Python 3.11, type hints, `from __future__ import annotations`, standard
  library first. No new dependency without asking: the allowed set is in
  `pyproject.toml`.
- Win32 through `ctypes` with `argtypes` and `restype` set on every function
  you call (64-bit handles are truncated otherwise). COM through `comtypes`.
- Every module imports cleanly on any OS and fails with a clear message only
  when a Windows-only function is actually called; guard with
  `sys.platform == "win32"` at call time, not at import time.
- Logging through `logging.getLogger("voxling.<module>")`. Never log keys,
  screenshots, typed text or element values.
- Tests never post real input, open the microphone, speak aloud or call a
  real model. They run with `.venv\Scripts\python.exe -m pytest`.
- User-facing text is plain, short and specific: say what happened and what
  to do next.

## Credit

Voxling's design (line commands dispatched as they stream, the change-gated
screen, the numbered element table, the mode set and the safety rules) follows
[Freefall](https://github.com/walidboulanouar/freefall) (MIT). Code adapted
from it is listed in `NOTICE`.
