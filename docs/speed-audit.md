# Speed audit (2026-12-19)

## In plain words

Voxling's own work is usually quick: most tools finish in well under a second. A job feels slow
for three other reasons:

- **The voice model stops part-way.** In about 4 of every 10 turns it says a sentence and then
  stops before the job is done. Voxling notices and reminds it to carry on, and each stop costs
  about 6 seconds.
- **Searching for a file walks the whole user folder** when the file isn't found early. That
  takes up to 10 seconds, while Windows' own search index answers the same question in under a
  fifth of a second.
- **The model sometimes calls a tool the wrong way.** Each wrong call costs about 3 seconds
  while it tries again.

Smaller costs come from a browser-reading warm-up that repeats needlessly, and from Office
starting cold. Fixing the first three issues should take roughly **5–15 seconds off a typical
multi-step job**. Nothing in this report drops the password masking or the rule that Voxling says
"done" only when it has checked.

Scope: I measured times only, changed no product code, sent no screen pictures or audio to any
model, and made no paid model calls. The log facts below are times, counts and tool names only.

---

## 1. Where the time goes (measurements)

### 1a. From Voxling's log (16–19 Dec 2026, 2,492 lines, 499 live tool calls)

**The big picture.** I looked at 57 conversations with at least two tool calls. Between the first
and last tool of each, 3,464 s passed in total:

| Where the time went | Seconds | Share | How it was measured |
|---|---|---|---|
| Inside tools (Voxling doing the work) | 466 | 13% | Sum of `live tool … s` |
| The model stopping early, then being reminded | ~440 | 13% | 76 stops × (4.3 s to the reminder + 1.4 s to the next tool, medians) |
| Retrying after a failed or refused call | ~290 | 8% | 72 retries, median 2.9 s each |
| Waiting 12 s on a reminder nobody answered | ~96 | 3% | 6 repeat reminders and 2 give-ups at `REPLY_GRACE_S` = 12 s |
| The rest: model thinking and talking, the user talking and answering questions | ~2,170 | 63% | The log can't split these two |

When a tool succeeds, the gap until the model calls the next tool has a median of **1.2 s** and
a mean of 4.4 s; the mean is pulled up by talk and by the user's turns.

**Request checks.** Voxling's decision model checks the request after every model turn. Of 224
checks, 91 said "not finished" (41%), 113 "no", 15 "unsure" and 5 were private. 86 led to an
"unfinished" reminder.

**Slowest tools and skills** (wall time per call, in seconds):

| Tool / skill | Calls | Median | p90 | Max | Total | Note |
|---|---|---|---|---|---|---|
| `images.generate` | 11 | 20.0 | 24.0 | 24.0 | 199 | The image model's own time |
| `act` | 163 | 0.61 | 2.86 | 15.06 | 196 | One 15 s outlier: a single target-pointing model call (16 Dec) |
| `files.find` | 24 | 0.04 | **10.02** | 10.03 | 62 | 5 calls hit the 10 s time limit; each walked the whole user folder |
| `confirm` | 17 | 0.00 | 8.88 | 10.99 | 43 | Waiting for the user's "yes", not Voxling |
| `web.video_summary` | 3 | 13.4 | 13.5 | 13.5 | 38 | Model-bound |
| `web.mail_draft` | 4 | 7.2 | 16.7 | 16.7 | 31 | All 4 failed: time-to-fail from the old attach bug, since fixed (see 1d) |
| `look` | 61 | 0.07 | 0.74 | 2.96 | 21 | |
| `web.mail_attach` | 4 | 6.2 | 8.2 | 8.2 | 21 | All failed (same bug) |
| `office.ppt_new` | 11 | 1.2 | 2.5 | 3.1 | 14 | |
| `command.run` | 4 | 3.0 | 3.95 | 3.95 | 12 | Includes the confirmation |
| `office.excel_new` | 9 | 0.0 | 6.5 | 6.5 | 8 | 6.5 s when Excel started cold |
| `office.word_new` | 6 | 0.84 | 2.9 | 2.9 | 7 | |
| `check` (tool) | 15 | 3.08 | 5.3 | 5.9 | 51 | Reading the screen: 0.26 s median; the rest is the vision model |
| Decision model | 234 | 0.27 | 0.55 | 7.4 | 95 | Mostly the request checks, off the main path |
| Planner turn | 9 | 1.3 | 7.4 | 7.4 | 22 | |

**Breakdowns of slow calls.** All 13 `slow live tool` lines together: execute 97.7 s, model
22.7 s, observe 0.9 s, settle 1.1 s. Observing and settling are not where the time goes.

**UI Automation snapshots** (31 logged as slow, over 0.6 s):

| Kind | Count | Median | Nodes (median) | Cause |
|---|---|---|---|---|
| "Warmed" (Chromium/Electron window with no web document) | 11 | **861 ms** | 53 | 0.62 s of fixed sleeps (0.12 + 0.2 + 0.3) plus 4 walks of a small tree. Repeats every 30 s per window (`WARM_RETRY_S`). |
| Large windows (Excel, Chrome pages) | 20 | 697 ms | 1,055 | About 0.75 ms per node |

**Other counts.**
- 13 live frames were skipped because the password masking couldn't read the window in time.
- The masking read itself is not on the job's main path.
- 3 settles failed.

### 1b. Probe: `files.find` over a synthetic tree (temp folder, 41,042 items)

| What | Time | Per item |
|---|---|---|
| Plain `os.walk` | 0.13 s | 3.2 µs |
| `files.find` with no match, the whole tree | 0.57 s | 13.9 µs |
| `files.find` in one named folder | < 0.01 s | |

From the profile, the in-Python cost is about 4× the raw walk:

- `Path(entry.path)` for every entry: 0.66 s of 1.43 s under the profiler;
- `area()`, which calls `_home()` and so `Path.resolve()`, a system call, once per folder;
- `in_secret_folder()` per folder.

At 14 µs per item, a 10 s limit covers about 700,000 items. On a real disk with a cold cache,
or with OneDrive placeholders, it covers far fewer. The search is depth-first and alphabetical
from `~`, so Desktop, Documents and Downloads get no priority.

### 1c. Probe: Windows Search index on this PC (`WSearch` running)

These queries were scoped to the user folder and counted rows only: no names were read or
printed.

| Query | Rows | First | Repeat |
|---|---|---|---|
| File name like a nonsense word | 0 | 161 ms | 28 ms |
| File name contains a common word | 200 (TOP 200) | 852 ms | 180 ms |
| Extension `.docx` | 200 | 98 ms | 47 ms |

### 1d. Probe: UI Automation on an invisible test window (child process, alpha 0, never shown)

| Window | Voxling's walk | Calls | One subtree cache fetch |
|---|---|---|---|
| 30 buttons + 30 edits (65 nodes) | 108 ms | 63 | 82 ms |
| 150 buttons + 150 edits (305 nodes) | 580 ms | 303 | 352 ms |

The walk makes about **one cross-process call per node**: every button gets its own
`BuildUpdatedCache` for children it doesn't have. Fetching the subtree once is about 38% faster
on Win32. Chromium windows are slower per call; the log shows 0.75–6.7 ms per node.

**Web mail.** All 8 `web.mail_draft` and `web.mail_attach` calls in the log failed. Their
8–17 s is time-to-fail from the attach bug fixed on 19 Dec (see the gmail-attach notes: about
6 s for the compose page, then about 8 s to fail). The success path hasn't been measured on a
real Gmail account yet. In the code, every wait polls a **full 500-element UI Automation
snapshot** of the browser (about 0.7–0.9 s on Chrome) plus a 0.4 s sleep, so each wait
overshoots by about 0.6 s on average, across 3–4 waits.

**Office.** Excel and PowerPoint were already running on this PC, so following the rules I
started no Excel probe. From the log, a cold start costs 2–6.5 s: `excel_new` 6.5 s,
`ppt_new` 3.1 s and `word_new` 2.9 s on their first calls. Later calls reuse the running app
through `GetActiveObject` and take 0.1–0.5 s.

### 1e. Wait and timeout constants that matter

| Constant | Value | File | Effect |
|---|---|---|---|
| `REPLY_GRACE_S` | 12 s | `brain/live/session.py` | Silence before a repeat reminder: seen 8 times |
| `NUDGE_S` | 6 s | `brain/live/session.py` | No reply after a tool result: seen 5 times |
| `STALL_S` | 8 s | `brain/live/session.py` | The model going quiet mid-sentence |
| Reminder waits for `_speaker_has_audio()` | until playback ends | `brain/live/session.py` | Part of the 4.3 s before each reminder |
| `time_limit_s` default | 10 s | `skills/files.py` | `files.find` time-outs |
| Chromium warm sleeps | 0.12 + 0.2 + 0.3 s | `win/uia.py` `_snapshot` | 11 slow snapshots |
| `WARM_RETRY_S` | 30 s | `win/uia.py` | Warm-up repeated for the same window |
| `_SECRET_WARM_PAUSES` | 0.1 + 0.15 + 0.25 s | `win/uia.py` | The same pattern in the masking scan |
| `STEP_S` | 0.4 s | `skills/webmail.py` | Poll interval, on top of a full snapshot per poll |
| `COMPOSE_WAIT_S` / `CHIP_WAIT_S` / `DIALOG_WAIT_S` | 30 / 30 / 12 s | `skills/webmail.py` | Upper bounds only; they matter on failure |
| `settle_timeout_ms` | 1500 | `core/config.py` | Already adaptive: ends after 1–2 still frames, typically 0.16 s |
| `CHECK_HEDGE_S` / `CHECK_MODEL_S` | 2.5 / 7 s | `brain/live/tools.py` | Already hedged |
| `SECRET_WAIT_S` / `WAIT_S` / `SLOW_WAIT_S` | 3 / 0.6 / 2.5 s | `tools.py`, `secret_mask.py` | Upper bounds; the masking read median is about 0.26 s |
| `silence_ms` (end of speech) | 650 ms | `brain/live/gemini.py` | Every user turn; see D5 |

---

## 2. Suggestions, ranked

Savings are per typical job: a voice request of 3–5 steps.

### Quick wins (days of work, low risk)

**Q1. `files.find`: ask Windows Search first, then known folders, then the full walk.**
- **Change:**
  - Query the index (`Search.CollatorDSO`, scoped to the user folder) for name and extension
    searches.
  - Run every hit through the same rules as now: `in_secret_folder`, `area`, `is_secret_file`,
    hidden files, and a check that the file exists.
  - Then scan Desktop, Documents, Downloads, OneDrive, Pictures and Voxling's save folder,
    newest first, so files saved seconds ago and not yet indexed are found.
  - Fall back to today's walk only when both find nothing.
  - Also make the walk itself faster:
    - match on `entry.name` before building a `Path`;
    - compute `_home()` once per search instead of `resolve()` per folder;
    - skip `in_secret_folder` for folders already known to be safe.

  This gives about 3–4× the speed of today's walk.
- **Saving:** up to **~9.9 s** on each search that now hits the time limit (5 of 24 calls, 61 s
  in all); 0.05–0.2 s otherwise.
- **Effort:** 1–2 days. **Risk:** low. The index can be stale or exclude folders, which the
  folder scan and the walk cover. Safety filters are unchanged. Text search inside files keeps
  today's path, or later uses the index's `CONTAINS` plus a local confirm read.
- **Files:** `skills/files.py`, a new `win/search_index.py`, tests with a fake index.

**Q2. Remind sooner when the model stops early.**
- **Change:**
  - **(a)** When the request check says "unfinished", send the reminder right away instead of
    waiting for the model's audio to finish playing. The next reply's audio queues behind the
    current audio, so nothing is cut off.
  - **(b)** Lower `REPLY_GRACE_S` from 12 s to about 5 s when *nothing at all* (no audio, no
    words, no tool call) has come back since the reminder.
- **Saving:** about 1–2 s on each of the ~0.4 early stops per turn, and about 7 s on each
  unanswered reminder (8 in the log). Roughly **2–4 s per job**.
- **Effort:** half a day plus tests. **Risk:** low to medium. Test that a reminder sent during
  playback isn't heard as the user interrupting (the echo guard), and that two reminders never
  overlap.
- **Files:** `brain/live/session.py` (`_judge_with`, `_watch_reply`, `REPLY_GRACE_S`), plus
  `tests/test_live_job_reliability.py`.

**Q3. Stop repeating the Chromium warm-up on windows where it never helps.**
- **Change:**
  - Remember, per window and title, that warming found no web document.
  - Don't warm that window again for about 5 minutes, or until its title changes.
  - Stop after the first re-walk if the node count didn't grow.
  - Apply the same rule to `_SECRET_WARM_PAUSES` in the masking scan.
- **Saving:** about **0.6 s** on each affected snapshot. 11 such snapshots in the log; each act
  or look in an Electron or Chromium app with no page would benefit.
- **Effort:** half a day. **Risk:** low. A newly loaded page changes the title, which re-arms
  the warm-up. The masking still reads the window before any picture goes out.
- **Files:** `win/uia.py` (`_snapshot`, `_scan_secrets`).

**Q4. Fewer wasted tool calls.**
- **Change:**
  - Log *which* argument failed validation, by field name only, so the worst schemas show.
    Today's log says only `invalid`.
  - Accept harmless slips: a single string where a list is expected, a number as a string, or
    an unknown extra key (dropped, with a note in the result).
  - Fix the descriptions for the most-failed skills: `files.find` (6 invalid), `excel_new` (4),
    `excel_chart_update` (4), `word_new` (2).
- **Saving:** about **3 s per avoided retry**. 72 retries in the log, 290 s in all, so about
  1–3 s per job.
- **Effort:** 1 day. **Risk:** low. Coercion is limited to types; nothing changes what a skill
  does or what it asks permission for.
- **Files:** `skills/runner.py` (validation), the skill schemas in `skills/*.py`.

**Q5. Talk less between steps (test it first).**
- **Change:** the live prompt tells the model to "Narrate each meaningful step aloud".
  Native-audio models often end their turn after speaking, and that drives the 41% "unfinished"
  rate. Instead:
  - say the plan in one sentence at the start ("I'll find the file, open it and draft the
    email"), work quietly, then say the result;
  - or narrate only in the *same reply* as the tool call.

  The on-screen orb and receipt already show progress.
- **Saving:** potentially the largest: early stops cost about 440 s, 13% of active time. If
  stops halve, that's about **3–6 s per job**, plus the speaking time itself.
- **Effort:** a prompt change plus an A/B run on real voice jobs. **Risk:** how it feels to
  users, not accuracy or safety. Non-technical users like hearing progress, so this could be a
  setting ("Talk while working: a little / a lot"), with the default chosen from the A/B result.
- **Files:** `brain/live/prompt.py`.

### Deeper changes (a week or more, or needs measuring with real models)

**D1. Whole-job skills for the commonest chains.** Each model round trip costs about 1.2 s of
thinking plus a ~40% chance of stopping early. These chains repeat in the log:

- find → open → read;
- Excel → chart → Word;
- find → draft an email with attachments.

One skill that does the whole chain and verifies itself, or a saved workflow (the workflow
feature exists), removes 2–4 round trips.
- **Saving:** **5–10 s** on those jobs. **Effort:** 2–4 days per chain.
- **Risk:** low if each skill reads its result back, as the Office skills already do, so "done"
  stays verified.
- **Files:** `skills/office.py`, `skills/files.py`, `brain/workflows.py`, `brain/live/prompt.py`.

**D2. Start Office early, when the user names it.** When the user's transcript clearly names
Excel, Word or PowerPoint and the app isn't running, start it on the COM thread right away,
while the model is still thinking.
- **Saving:** hides 1–3 s of a 2–6.5 s cold start, on first use only.
- **Effort:** 1–2 days. **Risk:** medium. An app could start that the job then doesn't need. Do
  **not** keep hidden instances warm from Voxling's start-up: Windows can open a file the user
  double-clicks inside that hidden instance, where they can't see it.
- **Files:** `skills/office.py`, the live session's transcript hook.

**D3. Cheaper UI Automation walks.**
- **Change:**
  - Don't fetch children for leaf controls such as named buttons, check boxes, radio buttons,
    hyperlinks and tab items (about half the calls on simple windows).
  - Fetch the subtree once for small Win32, WinForms or WPF windows (38% faster in the probe).
  - Give the job's own snapshots priority over background screen-summary reads on the single
    UI Automation worker (a tool can wait up to `INFLIGHT_WAIT_S` = 3 s behind a summary read).
- **Saving:** 0.1–0.4 s per snapshot; up to 3 s when a tool is stuck behind a summary read.
- **Effort:** 2–3 days. **Risk:** medium (accuracy). Chromium nests real buttons inside groups,
  so a leaf rule must be checked against the app benchmark (`bench/apps.py`) before it ships.
- **Files:** `win/uia.py`, `brain/live/tools.py`.

**D4. Web mail: wait on events, not on full snapshots.**
- **Change:**
  - Find the compose window, attach button and chip with a targeted name search (`FindFirst`)
    instead of a 500-element snapshot per poll.
  - Wake on WinEvents (the change watcher already exists in `win/events.py`) instead of fixed
    0.4 s sleeps.
  - Measure the success path on a real account first: every timing in the log is a failure.
  - Longer term, a Gmail connection (API draft with attachments) would take about 1–2 s and
    involve no browser at all.
- **Saving:** about 1–3 s per mail with attachments.
- **Effort:** 2 days (event waits) or more (API). **Risk:** low; success is still confirmed by
  the chip count.
- **Files:** `skills/webmail.py`, `win/events.py`.

**D5. Gemini Live settings. Measure before changing; this audit made no Live calls.**
- **Thinking level:** live sessions set none, so the model uses its default. Try `MINIMAL`
  against the default on the same 10 scripted jobs and compare the time to the first tool call.
  The check model's tests found minimal faster but sometimes stalled, so test, don't assume.
- **Instruction size:** about 33–36 KB (~9k tokens, 103–105 skills) at every connect. Trimming
  the skill catalogue to the skills that matter for the window in front could cut connect time
  and time to first token.
- **End-of-speech silence (650 ms):** leave it. Shorter cuts off slow or hesitant speakers, and
  the gain is only about 0.15 s per user turn.

### Things that look tempting but measured small (don't prioritise)

- **Running observe and execute in parallel:** observe was 0.9 s *in total* across all slow-call
  breakdowns.
- **Skipping or shortening settle:** settle is already adaptive (median about 0.16 s per act;
  1.1 s total across slow calls). Skipping it would weaken the "verified" rule for little gain.
- **Reusing the snapshot between act and check:** check reads the screen in 0.26 s (median);
  its 3 s is the vision model, which is already hedged.
- **Caching the decision model's answers:** 0.27 s per call (median), off the main path, and
  every question has a different context, so caching would rarely hit.
- **Streaming tool results:** tools are already short; the model is the waiting part.
- **Password masking:** not a bottleneck (13 skipped frames in 4 days; reads are reused for
  1.5 s). Keep it exactly as it is.

### One enabler worth adding first

Log one line per **request**: when it was heard, the first tool, the number of tools, early
stops, retries, and when it ended, as times and counts only. Today the log can't separate the
user's own speaking time from the model's time. With this line, every change above can be shown
to have saved time on the user's real PC.

---

## How this was measured

The probe scripts are in `scratch/speed-audit/` (git-ignored):

| Script | What it does |
|---|---|
| `logstats.py`, `gaps.py`, `timeline.py`, `templates.py` | Read `%LOCALAPPDATA%\Voxling\voxling.log` and print only tool names, counts and seconds |
| `probe_find.py` | Times `files.find` on a throwaway tree in `%TEMP%` |
| `probe_uia2.py`, `probe_uia3.py` | Time snapshots of an invisible tkinter window owned by a child process. The window is never shown and closes itself. |

The Windows Search timings came from row-count-only ADO queries run in PowerShell.

**Not measured:**
- Gemini Live latency with other settings (no paid Live calls were made);
- the Gmail success path;
- Excel cold start on this PC, because Excel was already running.
