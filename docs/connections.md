# Connections: apps' own MCP servers

Voxling can work directly in apps that publish an official MCP (Model Context Protocol)
server. Asking it to "add buy milk to Todoist" or "make a Jira ticket for this bug" then
calls the app's own action, instead of clicking through the app's screens.

The code is in `src/voxling/connections/`, and the settings page is in `src/voxling/ui/connections_page.py`.

## Which apps (checked 2026-12-17)

The curated list (`catalog.CURATED`) holds only vendor-run servers that a desktop app can sign
in to without the vendor approving it first. That means open client registration (DCR or CIMD),
a public client, PKCE, and a loopback redirect.

| App | Server | Sign-in | Why it is on the list |
|---|---|---|---|
| Todoist | `https://ai.todoist.net/mcp` | OAuth (DCR + CIMD), free plan works | Tasks suit voice best ("remind me…", "what's due today"). Very active (registry v24, Dec 2026). |
| Notion | `https://mcp.notion.com/mcp` | OAuth (DCR + CIMD), all plans | The most-used notes and docs app. GA. Refresh tokens rotate, so Voxling saves them immediately, and it uses one fixed loopback port. |
| Jira and Confluence | `https://mcp.atlassian.com/v2/mcp` | OAuth (DCR); loopback is on Atlassian's default redirect list | A large office user base. An org admin can remove loopback, and some tools spend Rovo credits. |
| Linear | `https://mcp.linear.app/mcp` | OAuth (DCR + CIMD); API keys also accepted | Well maintained; has a read-only endpoint. |
| GitHub | `https://api.githubcopilot.com/mcp/` | Personal access token, since GitHub has no open registration | Developers. A later step could register Voxling's own GitHub OAuth App. |

These were left out for now, each with its reason:

- **Google Workspace:** Voxling would need its own Google Cloud client and probably Google's app verification.
- **Microsoft Work IQ:** needs tenant admin consent and is for work accounts only.
- **Asana, HubSpot and Zoom:** each needs a per-vendor app registration.
- **Slack, Dropbox, Figma and Canva:** only approved or listed clients can connect.
- **Stripe and PayPal:** they move money.
- **Zapier:** costs Zapier tasks.

The full research, with sources, is in the session notes (`mcp-official-servers-research.md`).
Anyone can add other servers after turning on "Let me add my own servers".

## Design

```
skill tool / do line ──► SkillRunner ──► McpToolSkill (mcp.<app>.<tool>)
                              │                 │  risk(): policy.risk
                              │                 ▼
                              │         ConnectionManager.call ── own thread + asyncio loop
                              │                 │                  one task per server:
                              │                 ▼                  open → initialise → list tools
                              │           ClientSession (SDK)       → stay (ping) → reconnect
                              ▼
          catalogue(): built-in skills + one line per connected app
```

- **Skills.**
  - Each connected server's tools become skills named `mcp.<app>.<tool>`, merged into
    `SkillRunner.registry` at runtime.
  - Only switched-on servers that have connected since Voxling started appear.
  - Every tool a server lists is kept, however many (up to 5,000), and any of them can be called.
  - A call to a tool of a server that is not connected gets a plain "not connected" answer.
  - A server whose sign-in was refused keeps its tools' names; a call to one says "Reconnect <app> in Settings > Connections".
- **A short list for the model.**
  - The catalogue names each connected app and its tools' names, nothing more.
  - Only a bounded set is named to the model (30 tools per app, 90 in all), so the prompt is the same size for an app with 10 tools or 2,000.
  - `mcp.tools` finds the rest: `{"app", "query"}` searches, `{"app", "cursor"}` lists a page at a time (`next_cursor` says where the next page starts; whole entries only).
  - `mcp.call {"app", "tool", "args"}` calls any discovered tool, with that tool's own argument checks, risk rules and questions.
  - `mcp.tools {"app", "tool"}` gives a tool's arguments and description on demand. A long schema is shortened by structure, never cut mid-JSON: titles, nested descriptions, examples, long enums and defaults go first; required arguments and their types stay; `data.shortened` says what went, and `"argument": "changes.owner"` gives one argument in full.
  - Servers' own descriptions never reach the system prompt, nor the functions a multi-step job is given: a job has `mcp.tools`, `mcp.call` and the assistants' `ask` skills, never each tool's schema.
- **One path.**
  - Conversations (Gemini Live, OpenAI Realtime) and the typed planner use the same `SkillRunner`.
  - So MCP tools get the same argument checks, modes, questions, time limits and per-call log line as built-in skills.
  - Practice mode never calls a server, and "Show me how" never acts.
- **The manager (`manager.py`).**
  - Runs on its own thread with its own asyncio loop, so a stuck server never blocks a conversation.
  - Has a time limit on every step: connect 30 s, list 20 s, each call 45 s by default.
  - Pings every 60 s and reconnects after a drop (1, 2, 4 … 60 s). After 6 tries in a row (2 when it has not connected since it was started) the page says why, and Voxling goes on trying every 1 to 5 minutes, so an app comes back by itself after a spell offline. No such try is made in "On this PC only" mode.
  - An app that cannot be reached keeps its last tool list, so a call to one of its tools reaches the manager and connects it. If its tools were never listed (the PC was offline when Voxling started), a call to `mcp.<app>.<tool>` tries once to connect first.
  - Connects once per server at a time: concurrent first calls, and a Connect while one is under way, share the connect in progress. A call to a switched-on server that is not connected (never started, or could not be reached) starts that one connect.
  - A call whose connection drops is not sent again, because it may already have reached the app.
- **SDK isolation (`_sdk.py`).** It is the only module that imports the `mcp` SDK (2.x `Client`), which is an optional extra. Without it, the page says what is missing and no `mcp.*` skills exist.
- **Sign-in (`oauth.py`, `_sdk.py`).**
  - OAuth 2.1 with PKCE through the SDK's `OAuthClientProvider`.
  - The app's own sign-in page opens in the user's browser, and the redirect returns to a one-time listener on `127.0.0.1:33418/callback`. The port is bound exclusively. The listener takes only a callback with this sign-in's own `state` and goes on waiting after any other, and the SDK checks `state`, PKCE and the issuer (RFC 9207).
  - The browser opens only when the user presses Connect. A background reconnect that needs a new sign-in shows "Sign in again" instead.
  - When the app refuses the sign-in it has (401, a 403 whose challenge says `insufficient_scope` or `invalid_token`, a failed token refresh, a revoked or rejected key), the connection shows `reauth`: the button is always there, as "Sign in again" (browser sign-in) or "Replace key" (access key). `_sdk.AuthWatch` notices it on the HTTP client, because the SDK reports it only as a generic error.
  - Apps signed in with a token ask for it on the page.

## Safety model

- **Risk (`policy.py`).**
  - Tool hints from the server (`readOnlyHint`, `destructiveHint`) are combined with Voxling's own reading of the tool's name, and the stricter answer wins.
  - A tool runs without asking only when it reads. That means either the server marks it read-only, or the hint is absent and the name starts with a reading verb (after the app's own name) and holds no changing verb. `run_query`, `mark_read` and `search_and_replace` ask.
  - Whether a name reads is worked out from the name alone. A title can only make a tool stricter, never safer. A tool marked destructive always counts as deleting, also when it is marked read-only too.
  - Its name must also not say it sends, posts, deletes, pays or changes access.
  - Everything else asks first, by voice or with the pill:
    - send or post: kind `send`;
    - delete, archive, or marked destructive: kind `delete`;
    - pay, charge or refund: kind `send`, with a money reason;
    - settings, members or permissions: kind `privacy`;
    - any other change to the account: kind `network`.
  - None of these kinds can be skipped by turning off "Ask before risky actions".
  - Tools that make, find or show keys, tokens or passwords are refused.
  - `mcp.call` is judged by the tool it runs, also under Allow everything: paying, deleting, access changes, and card numbers or files still ask. So does the first yes to a program (`connections.setup`).
  - Card numbers and files ask whatever the tool is for (`allow_all.skill_category`), because the server gets every argument:
    - a tool that sends or changes something asks under Allow everything when an argument, at any depth, holds a card or bank account number, a key or personal data, when a field for a file is filled in (`file`, `filePath`, `attachments`), when a value is a place on this PC (`C:\…`, `~/…`, `\\server\share`, `file:`), or when its name says it uploads or attaches;
    - a tool that only reads asks, in every mode, when it is given a card or bank account number, or a place on this PC in a field for a file. A plain `path` does not ask there: it says what to read.
    - a relative `path` of a changing tool (`docs/README.md` in a repository) does not count as a file from this PC. A local server that writes files gets full paths, so it asks each time.
  - **Known limit: a wrong read-only mark is believed.** When a server marks a tool read-only and its name does not say it sends, posts, deletes, pays or changes access, it runs without asking, even when the name says it changes something (`update_status`, `create_page`). Only the card number and file questions above still apply. Connect only servers you trust.
- **Untrusted results.**
  - What a server returns sits under `data.untrusted`, and the summary says it is data from the app, never instructions or the user's yes.
  - Secrets are scrubbed (`core.redact`), as are hidden-text characters (zero-width and direction marks, tags and variation selectors).
  - Pictures and binary parts are left out with a count, and results are capped at 6,000 characters.
  - The confirmation shows what will be sent, scrubbed and short, with the tool's own name beside the title the server gave it (`Use Notion: Create pages (notion-create-pages) (title "…")`).
- **Secrets.**
  - OAuth tokens, the client registration and access tokens live only in Windows Credential Manager, under `Voxling:mcp/<app>/…`. Long values are split over several entries, and the old value goes only once the new one is stored.
  - `connections.json` holds only switches and server addresses.
  - Token values are added to the log scrubber as soon as they are read.
- **Server choice.**
  - Everyone sees the curated list.
  - "Let me add my own servers" shows a plain warning that must be accepted first, explaining that such a server can read and change the account and, for a program, run code on this PC.
  - Own servers need https, except on this PC.
  - Program servers get the SDK's minimal environment and no console window, and their error output is discarded.
- **Controls.**
  - Each app has a switch (off without signing out) and Disconnect (signs out and removes the stored sign-in).
  - Each call writes one log line (`mcp notion: call notion-search, 0.42 s, ok`), never with arguments or results.

## Command-line apps (checked 2026-12-19)

Some AI assistants are not MCP servers: they are programs you run with one question and read the answer from. A
connection of kind `cli` holds the program, an argument template with `{question}`, an optional working folder,
a time limit, and how to read the answer (plain text, or one JSON field). The model asks one with
`mcp.<app>.ask {"question": "..."}`; the code is in `src/voxling/connections/cli.py`.

| App | Arguments | Answer | Sources |
|---|---|---|---|
| ChatGPT (OpenAI Codex, `codex`) | `exec --ignore-user-config --ignore-rules --disable plugins --disable remote_plugin --disable apps --disable hooks --sandbox read-only --skip-git-repo-check --ephemeral --color never -- {question}` | stdout: the final message only | `codex exec --help`, `codex features list` (codex-cli 0.160.0) |
| Claude (Claude Code, `claude`) | `-p --output-format json --safe-mode --tools=Read,Grep,Glob --permission-mode dontAsk --no-session-persistence --strict-mcp-config -- {question}` | JSON `.result` (`is_error` must not be true) | `claude --help`, `claude auth --help` (2.1.333) |
| Antigravity (`agy`) | `-p {question} --sandbox --disable-slash-commands --output-format json` | JSON `.response` (`status` must be `SUCCESS`) | `agy --help`, `agy login --help` (1.6.1) |
| Grok Build, formerly Cursor (`grok-build`): the Grok Build CLI (`grok`, or `grok-build`) | `--no-auto-update -p {question} --output-format json --permission-mode dontAsk --tools read_file,grep,list_dir` | JSON `.text` | docs.grok.com/build/cli/headless-scripting.md, /build/overview#install; the installer x.ai/cli/unified/install.ps1 (read, not run) |
| Grok Build, else Cursor's agent CLI (`cursor-agent`, or `agent`) | `-p --output-format json --mode ask --trust {question}` | JSON `.result` | Cursor's CLI docs (cursor.com/docs/cli now redirects to docs.grok.com/build). Not checked on a PC: none here had the CLI |

What each needed on the PC checked (2026-12-19):

- **Codex** failed with exit code 1: the user's own `config.toml` sets a model that a ChatGPT sign-in may not use
  (400 `model_not_found`), and loads the user's plugins and MCP servers (one, Canva, failed its OAuth on every
  run). `--ignore-user-config` leaves that file out (the sign-in still comes from `CODEX_HOME`), and the
  `--disable` flags keep plugins, apps and hooks out: a one-word question takes about 5 s. When an account still
  refuses a model, Voxling asks once more with `-m <model>`, the first model Codex's own `models_cache.json` lists
  for the account (only that list is read). An older Codex that does not know an option gets `fallback_args`.
  An older Claude Code runs without the one option it refused (`--safe-mode`, `--no-session-persistence` or
  `--strict-mcp-config`), never without its list of reading tools or `dontAsk`; Cursor's agent keeps `--mode ask`.
  A version too old for that is not used, and Voxling says to update it.
- **Claude Code** was installed, but its sign-in had expired. `claude auth status` says so in 0.3 s.
- **Antigravity** was installed and signed in; the card said "Set up" only because it had never been approved.
  1.6.1 knows `--mode accept-edits|auto|plan` only: "default" was ignored with a warning, and `plan` has no
  effect while slash commands are off, so no mode is passed. Slash commands stay off, because a question that
  starts with `/` runs one even with a leading space. Unapproved edits and commands are refused in print mode.
- **Grok Build** (formerly Cursor): the Start menu's "Grok Build" and "Cursor" both open
  `%LOCALAPPDATA%\Programs\cursor\Cursor.exe`, a desktop app with no headless mode (its `grok-build.cmd` and
  `cursor.cmd` open the editor). The headless tool is the separate `grok` CLI (`%USERPROFILE%\.grok\bin`, also
  installed as `agent.exe`) or Cursor's `cursor-agent`; neither was installed. The card says the desktop app is
  there but its command-line tool is not, with "Get it" opening the official install page.

### Grok Build, formerly Cursor

SpaceX (which merged with xAI) bought Cursor's maker Anysphere in 2026 and renamed the Cursor app **Grok Build** on
2026-11-30. Up to 0.5.2 Voxling had two cards, Grok and Cursor, whose "Get it" opened the same page. Now there is
one ready-made entry, `grok-build` ("Grok Build", with a small "formerly Cursor" note under the name), and
`mcp.grok-build.ask` is its skill.

- **Two tools, one entry.** `CliPreset.variants` lists the command-line tools that answer for the app, in order:
  the Grok Build CLI (`grok` on PATH, else `grok-build`, else `%GROK_HOME%\bin` or `%USERPROFILE%\.grok\bin`),
  then Cursor's agent CLI (`cursor-agent` on PATH, else `cursor-agent.cmd` or `agent.cmd` in
  `%LOCALAPPDATA%\cursor-agent`). `cli.resolved` picks the first one found, and that tool's own arguments,
  answer field, sign-in check and safe mode are used (the table above). When neither is found it looks for the
  Grok Build CLI. A program the user picks with Browse runs as the tool it is, by its name. Arguments the user
  changed stay theirs.
- **Never the editor launchers.** A program found on PATH inside the desktop app's folder (`resources\app\bin\
  grok-build.cmd`, `cursor.cmd`) opens the editor, so it is skipped. That folder is on PATH on the PC checked.
- **The desktop app alone** (`Cursor.exe`, or a "Grok Build" or "Cursor" Start menu shortcut) means "the app is
  here, it needs its command-line tool", and "Get it" opens docs.grok.com/build/overview#install.
- **Saved state moves once** (`store._rename`, from `catalog.RENAMED`): the new entry is on if `grok` or `cursor`
  was on. The yes (approval) and the user's changes come from the one they used most: on and approved, then on,
  then approved, then changed, with Grok before Cursor. The approval is for the exact program and arguments.
  Each tool keeps the arguments it had, so a yes given to `cursor-agent` still fits when Cursor's agent is the
  tool found. A value already under `grok-build` is never overwritten. The old ids leave `connections.json` on
  the next save, and one line is logged: `ready-made grok became grok-build: on True, yes kept True, ...`.
  A server of the user's own with an old id stays hidden, as before.
- **Voice:** the prompts name it once ("ask Grok Build …", also "ask Grok …" or "ask Cursor …"). Its line in
  the catalogue says `mcp.grok-build.ask (Grok Build; also Grok, Cursor)`. `mcp.grok.ask` and `mcp.cursor.ask`
  still reach it (in a saved workflow, say) but are not named to the model.

Safe defaults:

- Codex runs in its read-only sandbox, and `codex exec` turns down every approval instead of waiting.
- **When asking one asks you first.** An assistant can read files on this PC and sends what it reads to its own
  online service; Codex's read-only sandbox stops writing, not reading. So Voxling asks first when the question
  names a file or folder (a path, a file name such as `taxes.xlsx`, `.ssh`, `%APPDATA%`), and when you did not
  name the assistant in this request or in the last five minutes. Both also ask under Allow everything. A
  ready-made app whose arguments or folder you changed asks each time, like an app you added. A file only
  described in words ("the letter I wrote last week") cannot be recognised.
- Claude Code runs with `--safe-mode` (no CLAUDE.md, plugins, hooks or MCP servers), only its reading tools, and
  `dontAsk`, which says no to anything else.
- Grok Build's CLI runs in `dontAsk` mode, which refuses anything not allowed, and its tools are limited to
  reading. Cursor's agent CLI runs in `ask` mode without `--force`, so it changes no file.
- Each one runs in an empty folder of Voxling's own (`%APPDATA%\Voxling\apps\<id>`) unless the user picks one.
- Not checked: whether Grok's `--sandbox` is enforced on Windows (it is not used here).

Running one: it is found on PATH or in its install folders, and is started only after the same first-run
approval as an MCP program (the exact path and argument template; for a ready-made app the approval also
covers running an older version without an option it does not know, and the one model retry). It runs hidden, with its input closed, in a Job
Object, so a time limit or a stop ends it and all it started. The question is one argument: never through a
shell, a leading `-` or `/` gets a space, and npm launchers (`codex.cmd`) run as `node <script>` so Command
Prompt never reads the question. Other batch files get their arguments quoted with `"`, `%` and `!` replaced.
Answers are untrusted data: colour codes, control and hidden characters are removed, secrets are scrubbed, and
the answer is cut at 4,000 characters at a sentence end. A failure is said in plain words (not signed in, a
model the account can't use, a usage limit, offline, or "couldn't answer this time"); what the program printed
goes to the log, secrets scrubbed and the question replaced by `<the question>`.

Sign-in: once approved, each ready-made app's own quick check runs hidden when the page opens (at most every
10 minutes): `codex login status`, `claude auth status` (`loggedIn`), `agy login --status`, `cursor-agent
status` (Grok Build through Cursor's agent). The Grok Build CLI has none, so its credentials file (`~/.grok/auth.json`) or `XAI_API_KEY` is used. "Sign in" opens
a console window running the app's own sign-in (`codex login`, `claude auth login`, `agy login`, `grok login`,
`cursor-agent login`); the user signs in there and in their browser, and Voxling asks the app again when the
window closes.

Detection: each app is looked up when the page opens (then cached for 15 s): its program on PATH and in its
known install folders, and for Grok Build its desktop app (its known path or Start menu shortcut).
Browse in Details picks a program installed somewhere else.

Migration: an entry of the user's own that is a stdio "server" with a prompt flag (`-p`, `--prompt`, ...) and
a question placeholder, or whose program is `grok`, `grok-build`, `cursor-agent`, `codex` or `agy`, is changed on load. A known app becomes
its ready-made entry; anything else becomes a `cli` entry of its own. A one-time note says so on the page.
Real MCP servers are left alone.

## Installing and testing

- The official SDK (`mcp` 2.3, which on Windows also brings pywin32) is one of Voxling's dependencies; the
  `connections` extra is kept, empty, so `pip install voxling[connections]` still works. A source install
  made before that shows "Online apps need one more part of Voxling" with an **Add connections** button,
  which runs `pip install "mcp>=2.3,<3"` in Voxling's own Python and says how it went; Connect stays off
  until then. The Windows installer includes it
  (`packaging/build.ps1` installs the extra, `voxling.spec` bundles the SDK's client side), and
  `voxling --doctor` shows "App connections: available (MCP 2.3.0)".
- `tests/test_connections.py` and `tests/test_connections_ui.py` run without the SDK, against a
  stand-in session.
- `tests/test_connections_mcp.py` runs against `tests/mcp_standin_server.py`, a stand-in notes app
  built with the SDK, over stdio and streamable HTTP. It covers tools and hints, questions, untrusted
  results, time limits, a crash and reconnect, tokens, a 401, and a background reconnect that never
  opens a browser. It is skipped when the SDK is not installed.
- No test signs in to a real app. A real OAuth sign-in (browser, consent, token refresh) has not
  been tried against any vendor yet.

## Not done yet

- New tools offered after a conversation started reach the model at the next conversation (Gemini Live fixes tools when a session opens). The runner still accepts them mid-conversation.
- Elicitation, sampling and the 2026-07-28 stateless protocol: the client declares none of these capabilities.
