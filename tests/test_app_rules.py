"""Settings > Apps judges the program a call really works in (voxling.skills.app_rules), not the words of the call.

Fakes only: a scripted PC (windows, app index), scripted browser windows and tabs. No real window, browser, file
association or network is used.
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from voxling.core import access as A
from voxling.core.config import Settings
from voxling.core.safety import SafetyGate
from voxling.skills import apps, browsers, files, new_window, video, web, web_links, web_read, webmail  # noqa: F401
from voxling.skills.base import REGISTRY, SkillResult
from voxling.skills.runner import DraftTracker, SkillRunner

from tests.test_skills_apps import FakeBackend, W

SLACK = W(1234, "slack", "general - Acme")
NOTES = W(21, "notepad", "slack notes.txt - Notepad")
VAULT = W(77, "keepassxc", "Passwords.kdbx")
CHROME = W(11, "chrome", "Morning news - Google Chrome")
EDGE = W(12, "msedge", "Weather - Microsoft Edge")
WINDOW_SKILLS = ("apps.close", "apps.force_quit", "apps.switch_to", "apps.window_state", "apps.arrange",
                 "apps.move_to_display", "apps.keep_on_top")
EXTRA = {"apps.window_state": {"state": "maximize"}, "apps.arrange": {"position": "left"}}


class Asker:
    def __init__(self, answer=True, then=None):
        self.answer, self.then, self.requests = answer, then, []

    async def __call__(self, request):
        self.requests.append(request)
        if self.then:
            self.then()
        return self.answer


class PC:
    def __init__(self, backend):
        self.b, self.settings = backend, Settings()
        self.access = A.Access(self.settings)

    def rules(self, **levels):
        self.settings.app_permissions = levels

    def call(self, name, args=None, ask=None, request=""):
        runner = SkillRunner(self.settings, gate=SafetyGate(access=self.access), registry=REGISTRY)
        runner.drafts = DraftTracker(request)
        return asyncio.run(runner.call(name, dict(args or {}), mode="background", confirm=ask or Asker()))


@pytest.fixture
def pc(monkeypatch):
    b = FakeBackend(windows=[SLACK, NOTES, VAULT, CHROME, EDGE], front=SLACK, apps_found={
        "team chat": ("shortcut", r"C:\x\Chat.lnk", "Chat"), "slack": ("shortcut", r"C:\x\Slack.lnk", "Slack"),
        "notepad": ("exe", r"C:\Windows\notepad.exe", "Notepad")})
    b.program_of = lambda kind, value: r"C:\x\slack.exe" if "Chat" in value else r"C:\x\Update.exe"
    act = b.activate
    b.activate = lambda hwnd: act(hwnd) and (setattr(b, "front", b.window_info(hwnd)) or True)
    previous = apps.set_backend(b)
    monkeypatch.setattr(new_window, "ENABLED", False)
    monkeypatch.setattr(new_window, "_program_for", lambda what, protocol=False: {
        ".txt": "notepad", ".xlsx": "excel", "mailto": "outlook"}.get(what, ""))
    monkeypatch.setattr(browsers, "WINDOWS", lambda: list(b.wins))
    monkeypatch.setattr(browsers, "INSTALLED", lambda: [browsers.Browser("chrome", "Google Chrome", "c.exe"),
                                                        browsers.Browser("msedge", "Microsoft Edge", "e.exe")])
    monkeypatch.setattr(browsers, "DEFAULT", lambda: "chrome")
    out = PC(b)
    A.install(out.access)
    yield out
    A.install(None)
    apps.set_backend(previous)


# --------------------------------------------------------------------------- windows


@pytest.mark.parametrize("target", ["slack", "", "#1234", "general - Acme"])
@pytest.mark.parametrize("name", WINDOW_SKILLS)
def test_a_blocked_app_is_refused_however_its_window_is_named(pc, name, target):
    pc.rules(slack="block")
    out = pc.call(name, {"target": target, **EXTRA.get(name, {})})
    assert out["status"] == "denied" and 'Slack is set to "Blocked"' in out["error"]
    assert pc.b.calls == []


def test_side_by_side_judges_both_windows(pc):
    pc.rules(slack="block")
    assert pc.call("apps.snap_side_by_side", {"left": "notepad", "right": "#1234"})["status"] == "denied"
    assert pc.b.calls == []


def test_a_window_that_only_mentions_the_blocked_app_is_judged_by_its_own_program(pc):
    pc.rules(slack="block")
    out = pc.call("apps.switch_to", {"target": "slack notes.txt"})
    assert out["ok"] and pc.b.calls == [("activate", 21)]


def test_ask_first_asks_for_a_window_named_by_its_id(pc):
    ask = Asker(answer=False)
    assert pc.call("apps.switch_to", {"target": "#77"}, ask)["status"] == "declined"  # a password manager
    assert len(ask.requests) == 1 and 'KeePassXC is set to "Ask first"' in ask.requests[0]["detail"]
    assert pc.call("apps.switch_to", {"target": "#77"}, Asker())["ok"]


@pytest.mark.parametrize("level", ["block", "ask"])
def test_the_window_that_came_to_the_front_during_the_question_is_not_acted_in(pc, level):
    pc.b.front = VAULT
    pc.rules(slack=level)

    def slack_comes_up():
        pc.b.front = SLACK

    out = pc.call("apps.close", {"target": ""}, Asker(then=slack_comes_up))
    assert not out["ok"] and "Slack is set to" in out["error"] and pc.b.calls == []


def test_an_argument_of_that_name_from_a_model_counts_for_nothing(pc):
    pc.rules(excel="block")
    assert pc.access.judge_skill("office.excel_chart", {A.PROGRAMS: ["notepad"]}).decision == "deny"


def test_the_window_lists_leave_hidden_apps_out_and_give_only_the_name_of_blocked_ones(pc):
    pc.rules(slack="hide", notepad="block")
    out = pc.call("apps.list")
    assert "slack" not in str(out).lower().replace("slack notes", "") and "general" not in str(out)
    assert {"app": "notepad", "blocked": True} in out["data"]["windows"] and "notes.txt" not in str(out)
    front = pc.call("apps.front")
    assert "general" not in str(front) and "slack" not in str(front).lower()


# --------------------------------------------------------------------------- opening apps and files


@pytest.mark.parametrize("name", ["team chat", "slack"])
def test_opening_judges_the_program_behind_a_shortcut_and_its_name(pc, name):
    pc.rules(slack="block")
    assert pc.call("apps.open", {"name": name})["status"] == "denied"
    assert pc.call("apps.open", {"name": "notepad"})["ok"] and pc.b.calls == [("open", "notepad")]


def test_opening_a_file_judges_the_program_that_opens_it(pc, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(files, "OPENER", lambda p: (opened.append(p.name) or True, ""))
    sheet, note = tmp_path / "Numbers.xlsx", tmp_path / "excel tips.txt"
    for p in (sheet, note):
        p.write_text("x")
    pc.rules(excel="block")
    out = pc.call("files.open", {"path": str(sheet)})
    assert out["status"] == "denied" and "Excel is set to" in out["error"] and opened == []
    assert pc.call("files.open", {"path": str(note)})["ok"] and opened == ["excel tips.txt"]


@pytest.mark.parametrize("target, hit, verdict", [
    ("team chat", ("shortcut", r"C:\x\Chat.lnk", "Chat"), "deny"),
    (r"C:\d\Numbers.xlsx", ("path", r"C:\d\Numbers.xlsx", "Numbers.xlsx"), None),
    ("https://example.com", ("url", "https://example.com", "example.com"), "deny"),
    (r"C:\d\slack.txt", ("path", r"C:\d\slack.txt", "slack.txt"), None),
])
def test_the_open_command_is_judged_by_what_it_opens(pc, target, hit, verdict):
    from voxling.skills.app_rules import opened_by

    shell = SimpleNamespace(resolve=lambda text: hit, shortcut_target=lambda value: r"C:\x\slack.exe")
    pc.rules(slack="block", chrome="block")
    pc.access.attach(opens=lambda text: opened_by(shell, text))
    got = pc.access.judge_command("open", text=target)
    assert (got.decision if got else None) == verdict


def test_a_place_on_another_computer_is_not_looked_at_before_the_user_says_yes(pc, monkeypatch):
    from voxling.skills import app_rules

    looked = []
    shell = SimpleNamespace(resolve=lambda text: looked.append(text))
    monkeypatch.setattr(app_rules.os.path, "isdir", lambda p: looked.append(p))
    pc.rules(slack="block")
    pc.access.attach(opens=lambda text: app_rules.opened_by(shell, text))
    assert pc.access.judge_command("open", text=r"\\server.example.com\share\notes.txt") is None
    assert app_rules.programs_of(shell, ("path", r"\\server.example.com\share\notes.txt", "notes.txt")) == []
    assert looked == []


def test_a_slow_look_up_leaves_the_judging_to_the_words(pc, monkeypatch):
    from voxling.skills import app_rules

    release = threading.Event()
    monkeypatch.setattr(app_rules, "LOOK_UP_S", 0.05)
    pc.rules(slack="block")
    pc.access.attach(opens=lambda text: app_rules.opened_by(SimpleNamespace(resolve=lambda t: release.wait(5) and None), text))
    assert pc.access.judge_command("open", text="slack").decision == "deny"
    release.set()


# --------------------------------------------------------------------------- the browser


@pytest.mark.parametrize("name, args", [
    ("web.open", {"url": "https://example.com"}), ("web.search", {"query": "news"}),
    ("web.links", {}), ("web.links", {"tab": "news"}), ("web.read", {"tabs": True}), ("web.read", {"list_tabs": True}),
    ("web.mail_draft", {"to": ["sam@example.com"], "subject": "Hi", "browser": "chrome"}), ("web.mail_read", {}),
    ("web.video_time", {"at": "10:00"}),
])
def test_a_blocked_browser_is_neither_opened_nor_read(pc, monkeypatch, name, args):
    def never(*a, **k):
        raise AssertionError("the browser was used")

    monkeypatch.setattr(browsers, "LAUNCH", never)
    monkeypatch.setattr(web, "OPENER", never)
    monkeypatch.setattr(web_read, "UIA", never)
    pc.b.wins = [CHROME]
    pc.rules(chrome="block")
    out = pc.call(name, args)
    assert out["status"] == "denied" and 'Chrome is set to "Blocked"' in out["error"]


def test_a_new_email_judges_the_mail_app(pc, monkeypatch):
    monkeypatch.setattr(browsers, "MAIL_HANDLER", lambda: "Outlook.mailto")
    pc.rules(outlook="block")
    assert pc.call("web.email", {"to": ["sam@example.com"]})["status"] == "denied"


class Tabs:
    """UI Automation over two browser windows with one tab each."""

    def __init__(self):
        self.read = []

    def snapshot(self, _table, hwnd, limit=0):
        self.read.append(hwnd)
        title = {11: "Morning news", 12: "Weather"}[hwnd]
        return SimpleNamespace(elements=[
            SimpleNamespace(role="tab", name=title, value=None),
            SimpleNamespace(role="field", name="Address and search bar", value=f"example.com/{hwnd}", secure=False)])

    def close(self):
        pass


def test_the_tab_list_leaves_out_a_blocked_browsers_windows(pc, monkeypatch):
    uia = Tabs()
    monkeypatch.setattr(web_read, "UIA", lambda: uia)
    pc.rules(chrome="block")
    out = pc.call("web.read", {"list_tabs": True}, request="which tabs are open?")
    assert out["ok"] and [t["title"] for t in out["data"]["tabs"]] == ["Weather"] and 11 not in uia.read
    assert [w.app for w, _app in web_links._browser_windows()] == ["msedge"]


def test_ask_first_on_a_browser_asks_before_its_tabs_are_listed(pc, monkeypatch):
    uia = Tabs()
    monkeypatch.setattr(web_read, "UIA", lambda: uia)
    pc.rules(chrome="ask")
    ask = Asker()
    out = pc.call("web.read", {"list_tabs": True}, ask, request="which tabs are open?")
    assert out["ok"] and len(out["data"]["tabs"]) == 2 and len(ask.requests) == 1
    uia.read.clear()
    assert pc.call("web.read", {"list_tabs": True}, Asker(answer=False))["status"] == "declined" and uia.read == []


def test_a_page_read_by_its_address_never_falls_back_to_a_browser_that_asks_first(pc, monkeypatch):
    uia = Tabs()
    monkeypatch.setattr(web_read, "UIA", lambda: uia)

    def refuses(client, url, **kw):
        raise web_read.FetchFailed(web_read.REFUSED, fallback=True)

    monkeypatch.setattr(web_read, "fetch", refuses)
    pc.rules(chrome="ask", msedge="block")
    ask = Asker()
    out = pc.call("web.read", {"urls": ["https://example.com/11"]}, ask)
    assert not out["ok"] and ask.requests == [] and uia.read == []


def test_a_blocked_browser_is_not_offered_for_a_signed_in_site(pc):
    pc.rules(chrome="block")
    choice = browsers.choose(pc.settings, signed_in=r"\bgmail\b")
    assert choice.browser.key == "msedge" and "only browser" not in choice.where()


# --------------------------------------------------------------------------- Outlook on this PC


@pytest.fixture
def outlook(monkeypatch):
    ran = []

    async def draft(args, ctx):
        ran.append(args)
        return SkillResult(True, "Drafted.")

    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: True)
    monkeypatch.setitem(REGISTRY, "office.outlook_draft", SimpleNamespace(run=draft))
    return ran


def outlook_draft(pc, ask):
    skill = REGISTRY["web.mail_draft"]
    args = {"service": "outlook", "to": ["sam@example.com"], "subject": "Hi", "body": "Hello"}
    return skill, args, pc.call("web.mail_draft", args, ask)


def test_an_outlook_draft_asks_first_when_outlook_does(pc, outlook):
    pc.rules(outlook="ask")
    ask = Asker(answer=False)
    assert outlook_draft(pc, ask)[2]["status"] == "declined" and outlook == [] and len(ask.requests) == 1
    assert outlook_draft(pc, Asker())[2]["ok"] and len(outlook) == 1


def test_a_blocked_outlook_is_never_used_for_a_web_draft(pc, outlook, monkeypatch):
    pc.rules(outlook="block", msedge="block")
    monkeypatch.setattr(webmail, "_mail_draft", lambda *a, **k: SkillResult(True, "On the web."))
    asyncio.run(webmail._outlook_on_this_pc({"service": "outlook", "to": ["sam@example.com"]},
                                            SimpleNamespace(settings=pc.settings)))
    assert outlook == []


# --------------------------------------------------------------------------- private tabs


@pytest.mark.parametrize("host, private", [
    ("mail.google.com", True), ("mail.yahoo.com", True), ("mail.proton.me", True), ("www.icloud.com", True),
    ("webmail.example.com", True), ("vault.bitwarden.com", True), ("my.1password.com", True),
    ("www.chase.com", True), ("secure.bankofamerica.com", True), ("www.hsbc.com.eg", True), ("rabobank.nl", True),
    ("www.paypal.com", True), ("news.yahoo.com", False), ("www.bbc.co.uk", False), ("data.worldbank.org", False),
    ("discover.example.com", False), ("example.com", False), ("en.wikipedia.org", False),
])
def test_mail_bank_and_password_tabs_are_left_out_unless_named(host, private):
    tab = web_read.OpenTab(1, "Chrome", "A page", f"https://{host}/home")
    assert (web_read._skipped_tab(tab) == "private") == private
