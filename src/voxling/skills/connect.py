"""Voxling's own Settings, and setting up a connection the way Settings > Connections does.

``voxling.settings`` opens Voxling's Settings window at a page (General, Your key, Conversation, Voice,
Connections, Spending, Safety, Advanced, ...) through the app's bridge (``events.show_settings``). Windows'
own Settings is ``system.open_settings``.

``connections.setup`` finishes what the Connections page's buttons do, for one app, so Voxling can offer it
after installing an AI app ("set up Grok Build") and then really do it. It calls the connection manager's own
actions (``voxling.connections.manager``), never copies of them:

* an AI app on this PC (a command-line app such as Grok Build, Claude, ChatGPT through Codex, Antigravity):
  look for it again (``rescan``, ``program``); turn it on with the user's yes, the same yes as the page's
  "Turn on" (``approve``, then ``sign_in``); when its own check says it is signed out, open its sign-in window
  as the page's "Sign in" does (``open_sign_in``), wait for the window to close and check again; then ask it
  the page's harmless "Try it" question (``try_it``) and report the answer.
* an online app (an MCP server): its program, if it runs on this PC, with the same yes; then the page's
  "Connect" (``sign_in``: the app's own sign-in in the browser, OAuth) and a check of what it can do. One
  whose sign-in is an access key opens Settings > Connections, where the key is pasted.

A sign-in can take the user longer than one step should wait: after ``SIGN_IN_WAIT_S`` the step says the
sign-in is still open, and calling it again picks up where it is.
"""
from __future__ import annotations

import asyncio
import logging
import time
import unicodedata
from typing import Any

from voxling.core.text import N_, fmt, join

from .base import FunctionSkill, Risk, SkillContext, SkillResult, register

log = logging.getLogger("voxling.skills.connect")

SIGN_IN_WAIT_S = 120.0  # how long one step waits for the user to finish signing in (a window or the browser)
CHECK_WAIT_S = 60.0  # the app's own quick sign-in check
POLL_S = 0.5

# Voxling's Settings pages, by key (``ui.settings.PAGES``), and the names people say for some.
SETTINGS_PAGES = ("conversation", "models", "spending", "voice", "shortcuts", "safety", "connections", "apps",
                  "workflows", "people", "privacy", "general", "advanced", "about")
_PAGE_WORDS = {"your key": "models", "key": "models", "api key": "models", "model": "models",
               "contacts": "people", "people list": "people", "guests": "people",
               "connection": "connections", "cost": "spending", "costs": "spending", "limits": "spending",
               "permissions": "apps", "shortcut": "shortcuts", "hotkeys": "shortcuts"}

NO_SETTINGS = N_("Voxling's Settings could not be opened from here. Open them from the tray icon.")  # tr: why a step did not work
NO_CONNECTIONS = N_("Connections are not available in this copy of Voxling.")  # tr: why a step did not work
UNKNOWN_APP = N_("Voxling has no connection called \"{app}\". The ones it knows are in Settings > Connections.")  # tr: why a step did not work; {app} is what the user said
CHANGED = N_("What Voxling would run for {app} changed since you were asked, so nothing was turned on. Ask again.")  # tr: why a step did not work; {app} is an app such as Grok Build
SIGN_IN_OPEN = N_("A window is open where {app} signs you in. Finish there, then ask Voxling to check.")  # tr: {app} is an app such as Grok Build
BROWSER_OPEN = N_("{app}'s sign-in is open in your browser. Finish there, then ask Voxling to check.")  # tr: {app} is an app such as Notion
NO_SIGN_IN_WINDOW = N_("Voxling couldn't open {app}'s sign-in window. {how}")  # tr: {app} is an app such as Grok Build; {how} says how to sign in
STILL_SIGNED_OUT = N_("{app} still says you are not signed in. {how}")  # tr: {app} is an app such as Grok Build; {how} says how to sign in
NEEDS_KEY = N_("{app} connects with an access key. Settings > Connections is open: press Connect there and paste "
               "the key.")  # tr: {app} is an app such as GitHub; "Connect" is a button


# --------------------------------------------------------------------------- voxling.settings


def _page(raw: str) -> str:
    key = " ".join(str(raw or "").strip().lower().replace("_", " ").split())
    key = _PAGE_WORDS.get(key, key)
    return key if key in SETTINGS_PAGES else ""


async def _open_settings(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    page = _page(args.get("page", ""))
    if args.get("page") and not page:
        return SkillResult(False, f"Voxling's Settings has no page {args.get('page')!r}; pages: "
                           + ", ".join(SETTINGS_PAGES) + ".",
                           error=fmt(N_("Voxling's Settings has no page called \"{page}\"."), page=str(args["page"])[:40]))  # tr: why a step did not work
    if not show_settings(ctx, page):
        return SkillResult(False, "Voxling's Settings could not be opened from here.", error=NO_SETTINGS)
    return SkillResult(True, f"Opened Voxling's Settings at {page or 'the last page'}.", {"page": page or "last"})


def show_settings(ctx: SkillContext, page: str) -> bool:
    """Open Voxling's own Settings at ``page`` through the app's bridge. False when nothing could take it."""
    show = getattr(ctx.events, "show_settings", None)
    if not callable(show):
        return False
    try:
        show(page)
    except Exception:  # noqa: BLE001 - a UI that is gone opens nothing
        log.warning("opening Voxling's Settings failed", exc_info=True)
        return False
    return True


register(FunctionSkill(
    name="voxling.settings",
    summary="Open Voxling's Settings. At a page: connections, models (Your key), voice, safety, spending...",
    params={"type": "object", "properties": {
        "page": {"type": "string", "maxLength": 40,
                 "description": "general, models (Your key), conversation, voice, connections, spending, safety, "
                                "advanced, apps, shortcuts, workflows, privacy or about"}},
        "additionalProperties": False},
    do=_open_settings,
    describe_fn=lambda args: fmt(N_("Open Voxling's Settings at {page}."), page=_page(args.get("page", "")) or "the last page"),  # tr: a step; {page} is a page of Voxling's Settings
    read_only=True,
))


# --------------------------------------------------------------------------- connections.setup


def _manager() -> Any:
    try:
        from voxling.connections.manager import current
    except Exception:  # noqa: BLE001 - the connections part is missing
        return None
    return current()


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).casefold()
    return " ".join("".join(c if c.isalnum() else " " for c in text if not unicodedata.combining(c)).split())


def find_spec(manager: Any, app: str) -> Any:
    """The connection the user means: its id, its name, an old id (grok, cursor) or another name it has
    ("Grok", "ChatGPT", "Codex"). None when there is none."""
    from voxling.connections.catalog import RENAMED, cli_preset

    want = _fold(app)
    if not want:
        return None
    specs = list(manager.specs())
    by_id = {s.id: s for s in specs}
    if want.replace(" ", "-") in by_id:
        return by_id[want.replace(" ", "-")]
    if want in RENAMED and RENAMED[want] in by_id:
        return by_id[RENAMED[want]]
    for spec in specs:
        names = {_fold(spec.name), _fold(spec.id)}
        preset = cli_preset(spec.id) if getattr(spec, "curated", False) else None
        if preset is not None:
            names |= {_fold(n) for n in getattr(preset, "also_called", ())}
        if want in names:
            return spec
    # "chatgpt" for "ChatGPT (Codex)", "grok build app": a whole word of the name, either way round
    for spec in specs:
        words = set(_fold(spec.name).split()) | {_fold(spec.id)}
        if set(want.split()) & words - {"app", "the", "my"}:
            return spec
    return None


async def _prepare(args: dict[str, Any], ctx: SkillContext) -> dict[str, Any] | SkillResult:
    manager = _manager()
    if manager is None:
        return SkillResult(False, "Connections are not available.", error=NO_CONNECTIONS)
    spec = find_spec(manager, str(args.get("app") or ""))
    if spec is None:
        names = ", ".join(s.name for s in manager.specs())[:400]
        return SkillResult(False, f"There is no connection called {args.get('app')!r}. Known: {names}.",
                           error=fmt(UNKNOWN_APP, app=str(args.get("app") or "")[:60]))
    # Look for it afresh, as the page does when it opens: it may have been installed a moment ago.
    await asyncio.to_thread(manager.rescan)
    program = await asyncio.to_thread(manager.program, spec.id) if spec.transport in ("cli", "stdio") else None
    if spec.transport == "cli" and program is None:
        from voxling.connections import cli

        return SkillResult(False, f"{spec.name} is not on this PC (or not where Voxling looks). If it was just "
                           "installed, a new sign-in to Windows may be needed for it to show.",
                           {"app": spec.name, "state": "missing"}, error=cli.missing_message(spec))
    out = dict(args)
    out["_id"] = spec.id
    out["_name"] = spec.name
    out["_kind"] = spec.transport
    out["_needs_yes"] = bool(manager.needs_approval(spec.id))
    if program is not None:
        out["_path"], out["_key"] = program.path, program.key
    st = manager.status(spec.id)
    from voxling.connections import manager as M

    out["_connected"] = spec.transport != "cli" and st.state == M.CONNECTED
    out["_own"] = not getattr(spec, "curated", True)
    return out


def _risk(args: dict[str, Any], ctx: SkillContext) -> Risk:
    name = str(args.get("_name") or args.get("app") or "")
    if args.get("_needs_yes"):
        from voxling.connections.catalog import cli_preset

        if args.get("_kind") == "cli":
            preset = cli_preset(str(args.get("_id") or ""))
            reason = fmt(N_("Voxling will turn on {app}: it runs {path} hidden when you ask it something, and your "
                            "question goes to {app}'s own service, with your account there."),
                         app=name, path=str(args.get("_path") or ""))  # tr: the yes before Voxling first runs an AI app on this PC; {path} is the program's full path
            return Risk("confirm", join(reason, preset.mode) if preset is not None and preset.mode else reason,
                        "command")
        return Risk("confirm", fmt(N_("Voxling will start {path} on this PC for {app}, with your rights."),
                                   app=name, path=str(args.get("_path") or "")), "command")  # tr: the yes before Voxling starts a connection's program; {path} is its full path
    if args.get("_kind") == "cli" and args.get("_own"):
        # An app the user added runs however they set it up: its test question asks, as its ask skill does.
        return Risk("confirm", fmt(N_("Voxling will run {app} on this PC with a test question."), app=name),  # tr: the yes before asking a command-line app the user added a test question
                    "command")
    if args.get("_kind") in ("http", "stdio") and not args.get("_connected"):
        return Risk("confirm", fmt(N_("Voxling will connect {app}: its sign-in opens in your browser, and once you "
                                      "allow it there, Voxling can use {app} for you."), app=name), "network", permission="settings")  # tr: the yes before connecting an online app such as Notion
    return Risk.safe()


def _describe(args: dict[str, Any]) -> str:
    return fmt(N_("Set up the connection to {app}."), app=str(args.get("_name") or args.get("app") or ""))  # tr: a step; {app} is an app such as Grok Build


async def _await(fut: Any, timeout: float) -> Any:
    """A manager future's result, waited for off the event loop. Raises TimeoutError when it takes longer."""
    return await asyncio.to_thread(fut.result, timeout)


async def _setup_cli(manager: Any, args: dict[str, Any], app: str) -> SkillResult:
    from voxling.connections import cli
    from voxling.connections import manager as M

    sid = str(args["_id"])
    spec = manager.spec(sid)
    steps: list[str] = []
    if args.get("_needs_yes"):
        found = await asyncio.to_thread(manager.program, sid)
        if found is None or found.key != args.get("_key") or manager.approve(sid, found) is None:
            return SkillResult(False, f"What Voxling would run for {app} changed; nothing was turned on. Call "
                               "connections.setup again to ask the user anew.", error=fmt(CHANGED, app=app))
        steps.append("turned on")
    message = await _await(manager.sign_in(sid), M.CONNECT_TIMEOUT_S)  # the page's yes ends in this: on, and checked
    state = manager.status(sid).state
    if state in (M.MISSING, M.APPROVE):
        return SkillResult(False, f"{app} could not be turned on: {message}", {"app": app, "state": state},
                           error=message or fmt(M.APP_FAILED, app=app))
    # Signed in? The app's own quick check, as the page asks it.
    signed = manager.sign_in_known(sid)
    fut = manager.check_sign_in(sid, force=True)
    if fut is not None:
        try:
            signed = await _await(fut, CHECK_WAIT_S)
        except TimeoutError:
            signed = None
    if signed is False or manager.status(sid).state == M.NEEDS_SIGN_IN:
        if not await asyncio.to_thread(manager.open_sign_in, sid):
            how = cli.sign_in_how(spec)
            return SkillResult(False, f"{app} needs a sign-in, and its sign-in window could not open.",
                               {"app": app, "state": "needs_sign_in"}, error=fmt(NO_SIGN_IN_WINDOW, app=app, how=how))
        steps.append("opened its sign-in window")
        end = time.monotonic() + SIGN_IN_WAIT_S
        while time.monotonic() < end and manager.status(sid).state == M.SIGNING_IN:
            await asyncio.sleep(POLL_S)
        if manager.status(sid).state == M.SIGNING_IN:
            return SkillResult(False, f"{app}'s sign-in window is open and the user has not finished. Tell them to "
                               "finish signing in there and say when done; then call connections.setup again.",
                               {"app": app, "state": "signing_in", "done": steps},
                               error=fmt(SIGN_IN_OPEN, app=app))
        # The window closed: the manager asks the app again (``open_sign_in``'s watcher). Wait for that answer.
        end = time.monotonic() + CHECK_WAIT_S
        while time.monotonic() < end and manager.sign_in_known(sid) is None:
            await asyncio.sleep(POLL_S)
        if manager.sign_in_known(sid) is False:
            how = cli.sign_in_how(spec)
            return SkillResult(False, f"The sign-in window closed, but {app} still says it is not signed in.",
                               {"app": app, "state": "needs_sign_in", "done": steps},
                               error=fmt(STILL_SIGNED_OUT, app=app, how=how))
        steps.append("signed in")
    # "Try it": the page's harmless question.
    outcome = await _await(manager.try_it(sid), float(getattr(spec, "timeout_s", 45.0)) + 60.0)
    if not getattr(outcome, "ok", False):
        return SkillResult(False, f"{app} is turned on, but its test question failed: "
                           f"{getattr(outcome, 'message', '') or 'no answer'}.",
                           {"app": app, "state": getattr(outcome, "code", "") or "failed", "done": steps},
                           error=getattr(outcome, "message", "") or fmt(M.APP_FAILED, app=app))
    answer = str(getattr(outcome, "answer", "") or "")[:300]
    return SkillResult(True, f"{app} is set up and answered the test question ({', '.join(steps) or 'already on'}). "
                       f"Its answer: {answer!r}. From now on the user can ask it things through mcp.{sid}.ask.",
                       {"app": app, "state": "ready", "done": steps, "skill": f"mcp.{sid}.ask"},
                       verified=True, seen=f"{app} answered a test question")


async def _setup_online(manager: Any, args: dict[str, Any], app: str, ctx: SkillContext) -> SkillResult:
    from voxling.connections import manager as M

    sid = str(args["_id"])
    spec = manager.spec(sid)
    steps: list[str] = []
    if args.get("_needs_yes"):
        found = await asyncio.to_thread(manager.program, sid)
        if found is None or found.key != args.get("_key") or manager.approve(sid, found) is None:
            return SkillResult(False, f"What Voxling would run for {app} changed; nothing was turned on.",
                               error=fmt(CHANGED, app=app))
        steps.append("allowed its program")
    if getattr(spec, "auth", "") == "token" and not manager.signed_in(sid):
        show_settings(ctx, "connections")
        return SkillResult(False, f"{app} connects with an access key the user pastes; Voxling opened Settings > "
                           "Connections for that. Tell them to press Connect there and paste it.",
                           {"app": app, "state": "needs_key"}, error=fmt(NEEDS_KEY, app=app))
    st = manager.status(sid)
    if st.state != M.CONNECTED:
        fut = manager.sign_in(sid)  # the page's Connect: the app's sign-in in the browser when needed, then connect
        steps.append("started its sign-in")
        try:
            message = await _await(fut, SIGN_IN_WAIT_S)
        except TimeoutError:
            return SkillResult(False, f"{app}'s sign-in is open in the browser and not finished yet. Tell the user to "
                               "finish there and say when done; then call connections.setup again.",
                               {"app": app, "state": "signing_in", "done": steps}, error=fmt(BROWSER_OPEN, app=app))
        st = manager.status(sid)
        if message or st.state != M.CONNECTED:
            return SkillResult(False, f"{app} did not connect: {message or st.message or st.state}.",
                               {"app": app, "state": st.state, "done": steps},
                               error=message or st.message or fmt(M.APP_FAILED, app=app))
    return SkillResult(True, f"{app} is connected: Voxling can use {st.tools} of its actions (mcp.{sid}.*).",
                       {"app": app, "state": "connected", "tools": st.tools, "done": steps},
                       verified=True, seen=f"{app} connected with {st.tools} actions")


async def _setup(args: dict[str, Any], ctx: SkillContext) -> SkillResult:
    if "_id" not in args:
        prepared = await _prepare(args, ctx)  # called without the runner (a chain, a test)
        if isinstance(prepared, SkillResult):
            return prepared
        args = prepared
    manager = _manager()
    if manager is None:
        return SkillResult(False, "Connections are not available.", error=NO_CONNECTIONS)
    app = str(args.get("_name") or args.get("app") or "")
    try:
        if args.get("_kind") == "cli":
            result = await _setup_cli(manager, args, app)
        else:
            result = await _setup_online(manager, args, app, ctx)
    except TimeoutError:
        return SkillResult(False, f"Setting up {app} took too long.", {"app": app, "state": "timeout"},
                           error=fmt(N_("Setting up {app} took too long. Try it in Settings > Connections."), app=app))  # tr: why a step did not work; {app} is an app such as Grok Build
    log.info("connections.setup %s: %s", args.get("_id"), (result.data or {}).get("state", "ok" if result.ok else "failed"))
    return result


_SETUP = FunctionSkill(
    name="connections.setup",
    summary=("Connect an AI or online app. As Settings > Connections does for Grok Build, Claude, Codex, "
             "Antigravity, Notion...: turn on, sign in, try it."),
    params={"type": "object", "properties": {
        "app": {"type": "string", "minLength": 1, "maxLength": 80, "description": "The app, e.g. Grok Build."}},
        "required": ["app"], "additionalProperties": False},
    do=_setup,
    describe_fn=_describe,
    risk_fn=_risk,
    prepare_fn=_prepare,
)
_SETUP.timeout_s = SIGN_IN_WAIT_S + CHECK_WAIT_S + 240
register(_SETUP)
