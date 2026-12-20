"""voxling.settings and connections.setup: Voxling finishes the setup it offers (20 Dec 2026).

After installing Grok Build, Voxling offered to finish its setup in Connections, called Windows' Settings
(system.open_settings), failed and said it couldn't. connections.setup runs the Connections page's own steps
through the manager; these tests use a fake manager with the same methods.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from types import SimpleNamespace

import pytest

from voxling.connections import cli
from voxling.connections import manager as M
from voxling.connections.catalog import CURATED, cli_preset
from voxling.connections.programs import Program
from voxling.core.config import Settings
from voxling.skills import connect, load_all
from voxling.skills.base import SkillContext
from voxling.skills.runner import SkillRunner


def run(coro):
    return asyncio.run(coro)


def done(value):
    fut: concurrent.futures.Future = concurrent.futures.Future()
    fut.set_result(value)
    return fut


GROK = cli_preset("grok-build").spec()
NOTION = next(s for s in CURATED if s.id == "notion")
PROGRAM = Program(r"C:\Users\me\.grok\bin\grok.exe", ())


class FakeManager:
    """The ConnectionManager methods connections.setup calls, with what each was asked."""

    def __init__(self, *, approved=False, signed_in=True, sign_in_window=True, finish_sign_in=True,
                 answer="I am ready.", online_result=""):
        self.calls: list[tuple] = []
        self.approved = approved
        self.signed = signed_in
        self.window = sign_in_window
        self.finish = finish_sign_in
        self.answer = answer
        self.online_result = online_result
        self.states = {GROK.id: M.OFF, NOTION.id: M.SIGNED_OUT}
        self.known = None

    def specs(self):
        return [NOTION, GROK]

    def spec(self, sid):
        return next((s for s in self.specs() if s.id == sid), None)

    def rescan(self):
        self.calls.append(("rescan",))

    def program(self, sid):
        return PROGRAM if sid == GROK.id else None

    def needs_approval(self, sid):
        return sid == GROK.id and not self.approved

    def approve(self, sid, program=None):
        self.calls.append(("approve", sid))
        self.approved = True
        return PROGRAM

    def status(self, sid):
        return M.Status(self.states.get(sid, M.OFF), tools=12 if self.states.get(sid) == M.CONNECTED else 0)

    def signed_in(self, sid):
        return False

    def sign_in(self, sid):
        self.calls.append(("sign_in", sid))
        if sid == GROK.id:
            self.states[sid] = M.READY if self.signed else M.NEEDS_SIGN_IN
            return done("")
        if self.online_result is None:
            return concurrent.futures.Future()  # the browser sign-in is still open
        self.states[sid] = M.CONNECTED if not self.online_result else M.ERROR
        return done(self.online_result)

    def sign_in_known(self, sid):
        return self.known

    def check_sign_in(self, sid, *, force=False):
        self.calls.append(("check_sign_in", sid))
        self.known = self.signed
        return done(self.signed)

    def open_sign_in(self, sid):
        self.calls.append(("open_sign_in", sid))
        if not self.window:
            return False
        self.states[sid] = M.SIGNING_IN
        self.known = None

        def closes():  # the user signs in and the window closes; the manager asks the app again
            self.signed = self.finish
            self.states[sid] = M.READY if self.finish else M.NEEDS_SIGN_IN
            self.known = self.finish

        if self.finish is not None:
            threading.Timer(0.05, closes).start()
        return True

    def try_it(self, sid):
        self.calls.append(("try_it", sid))
        return done(cli.Outcome(True, answer=self.answer, seconds=1.5))


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(connect, "POLL_S", 0.01)
    monkeypatch.setattr(connect, "SIGN_IN_WAIT_S", 2.0)
    monkeypatch.setattr(connect, "CHECK_WAIT_S", 2.0)
    holder = {}

    def use(**kw):
        holder["m"] = FakeManager(**kw)
        M.install(holder["m"])
        return holder["m"]

    yield use
    M.install(None)


class Asker:
    def __init__(self, answer=True):
        self.answer = answer
        self.requests: list[dict] = []

    async def __call__(self, request):
        self.requests.append(request)
        return self.answer


def runner(events=None):
    registry = load_all()
    r = SkillRunner(Settings(), registry={k: registry[k] for k in ("voxling.settings", "connections.setup")})
    if events is not None:
        r.events = events
    return r


# --------------------------------------------------------------------------- voxling.settings


class Events:
    def __init__(self):
        self.pages: list[str] = []

    def show_settings(self, page=""):
        self.pages.append(page)


@pytest.mark.parametrize("asked,page", [("connections", "connections"), ("Your key", "models"),
                                        ("voice", "voice"), ("Spending", "spending"), ("general", "general"),
                                        ("safety", "safety"), ("advanced", "advanced"), ("conversation", "conversation")])
def test_the_settings_skill_opens_the_right_page_through_the_bridge(asked, page):
    ev = Events()
    out = run(connect._open_settings({"page": asked}, SkillContext(settings=None, events=ev)))
    assert out.ok and ev.pages == [page]


def test_an_unknown_page_opens_nothing_and_no_bridge_says_so():
    ev = Events()
    out = run(connect._open_settings({"page": "bluetooth"}, SkillContext(settings=None, events=ev)))
    assert not out.ok and not ev.pages
    out = run(connect._open_settings({"page": "voice"}, SkillContext(settings=None, events=None)))
    assert not out.ok and out.error == connect.NO_SETTINGS


def test_the_controller_events_emit_the_bridge_signal():
    from voxling.controller import _Events

    seen: list[str] = []
    bridge = SimpleNamespace(showSettingsRequested=SimpleNamespace(emit=seen.append))
    _Events(SimpleNamespace(bridge=bridge)).show_settings("connections")
    assert seen == ["connections"]


def test_windows_settings_points_to_voxlings_own_for_its_pages():
    from voxling.skills import system

    out = run(system._open_settings({"page": "Voxling connections"}, SkillContext(settings=None)))
    assert not out.ok and "voxling.settings" in out.summary and "connections.setup" in out.summary


# --------------------------------------------------------------------------- connections.setup: an AI app on this PC


def test_finding_the_app_by_its_names(fake):
    m = fake()
    for said in ("Grok Build", "grok", "grok-build", "Cursor", "GROK BUILD"):
        assert connect.find_spec(m, said) is GROK, said
    assert connect.find_spec(m, "notion") is NOTION
    assert connect.find_spec(m, "photoshop") is None


def test_setup_turns_on_with_a_yes_signs_in_and_tries(fake):
    m = fake(approved=False, signed_in=False)
    ask = Asker(True)
    out = run(runner().call("connections.setup", {"app": "Grok Build"}, mode="background", confirm=ask))
    assert out["status"] == "done" and out["ok"], out
    assert ask.requests and PROGRAM.path in ask.requests[0]["detail"]  # the same yes as the page's "Turn on"
    order = [c[0] for c in m.calls]
    assert order.index("approve") < order.index("sign_in") < order.index("open_sign_in") < order.index("try_it")
    assert out["data"]["state"] == "ready" and out["data"]["skill"] == "mcp.grok-build.ask"
    assert "I am ready." in out["summary"]


def test_a_no_turns_nothing_on(fake):
    m = fake(approved=False)
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="background", confirm=Asker(False)))
    assert out["status"] == "declined" and not any(c[0] in ("approve", "sign_in", "try_it") for c in m.calls)


def test_already_on_and_signed_in_it_only_tries_without_a_question(fake):
    m = fake(approved=True, signed_in=True)
    ask = Asker(True)
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="background", confirm=ask))
    assert out["status"] == "done" and not ask.requests
    assert ("open_sign_in", GROK.id) not in m.calls and ("try_it", GROK.id) in m.calls


def test_a_sign_in_still_open_says_so_and_a_second_call_finishes(fake):
    m = fake(approved=True, signed_in=False, finish_sign_in=None)  # the window stays open
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="background", confirm=Asker()))
    assert not out["ok"] and out["data"]["state"] == "signing_in" and "call connections.setup again" in out["summary"]
    assert ("try_it", GROK.id) not in m.calls
    m.states[GROK.id], m.signed, m.known = M.READY, True, True  # the user finished
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="background", confirm=Asker()))
    assert out["ok"] and ("try_it", GROK.id) in m.calls


def test_still_signed_out_after_the_window_closes(fake):
    fake(approved=True, signed_in=False, finish_sign_in=False)
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="background", confirm=Asker()))
    assert not out["ok"] and out["data"]["state"] == "needs_sign_in"


def test_a_missing_app_is_reported_not_set_up(fake, monkeypatch):
    m = fake()
    monkeypatch.setattr(m, "program", lambda sid: None)
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="background", confirm=Asker()))
    assert not out["ok"] and out["data"]["state"] == "missing" and not any(c[0] == "sign_in" for c in m.calls)


def test_practice_describes_and_runs_nothing(fake):
    m = fake(approved=False)
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="dry-run", confirm=Asker()))
    assert out["status"] == "practice" and not any(c[0] in ("approve", "sign_in", "try_it") for c in m.calls)


# --------------------------------------------------------------------------- connections.setup: an online app


def test_an_online_app_connects_through_the_pages_connect(fake):
    m = fake(online_result="")
    ask = Asker(True)
    out = run(runner().call("connections.setup", {"app": "Notion"}, mode="background", confirm=ask))
    assert out["ok"] and ("sign_in", NOTION.id) in m.calls and out["data"]["tools"] == 12
    assert ask.requests and "browser" in ask.requests[0]["detail"]


def test_an_online_sign_in_not_finished_yet(fake):
    fake(online_result=None)
    out = run(runner().call("connections.setup", {"app": "Notion"}, mode="background", confirm=Asker()))
    assert not out["ok"] and out["data"]["state"] == "signing_in"


def test_an_unknown_app_names_the_known_ones(fake):
    fake()
    out = run(runner().call("connections.setup", {"app": "photoshop"}, mode="background", confirm=Asker()))
    assert not out["ok"] and "Grok Build" in out["summary"]


def test_no_connections_part(fake):
    M.install(None)
    out = run(runner().call("connections.setup", {"app": "grok"}, mode="background", confirm=Asker()))
    assert not out["ok"]


def test_the_new_skills_are_in_the_catalogue_and_nothing_else_was_shortened():
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue

    registry = load_all()
    text = catalogue(registry)
    assert len(text.encode()) <= CATALOGUE_BUDGET
    new = [l for l in text.splitlines() if l.startswith(("voxling.settings(", "connections.setup("))
           or l in ("[voxling]", "[connections]")]
    assert len(new) == 4
    without = catalogue({k: v for k, v in registry.items() if k not in ("voxling.settings", "connections.setup")},
                        budget=CATALOGUE_BUDGET - sum(len(l.encode()) + 1 for l in new))
    assert [l for l in text.splitlines() if l not in new] == without.splitlines()
