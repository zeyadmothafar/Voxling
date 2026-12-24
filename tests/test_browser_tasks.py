"""Browser tasks: which browser a web job uses, attaching a file in web mail, and YouTube staying in its tab.

Everything runs against stand-ins: installed browsers and the Windows default are lists, starting a browser
records the call, the browser and the Windows file dialog are a small fake screen, and the YouTube tabs are
fake windows. No test reads the registry, starts a browser, opens a dialog or touches media."""
from __future__ import annotations

import asyncio
import base64
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from voxling.core import private
from voxling.core.config import load_settings
from voxling.core.types import ActionResult, Element, WindowInfo
from voxling.skills import browsers, video, web, webmail
from voxling.skills.base import REGISTRY, SkillContext, load_all

load_all()

CHROME = browsers.Browser("chrome", "Google Chrome", r"C:\Browsers\chrome.exe")
EDGE = browsers.Browser("msedge", "Microsoft Edge", r"C:\Browsers\msedge.exe")
BRAVE = browsers.Browser("brave", "Brave", r"C:\Browsers\brave.exe")
ID = "dQw4w9WgXcQ"


# A new email was asked for and the browser has not been given its address yet: the page of that email is not there.
# ``FakeMail`` stands for the page the address opens. Until 24 Dec 2026 it was there from the start, so nothing told
# a new email from one that was open before. Set while the skill looks at what is open before the launch (a fixture
# in ``conftest.py`` does that, whichever way a test runs the skill).
NOT_YET = [False]


@pytest.fixture
def launched(monkeypatch) -> list[tuple[str, str]]:
    """Browsers started: (browser key or "default", url)."""
    calls: list[tuple[str, str]] = []

    def launch(browser, url):
        calls.append((browser.key if browser else "default", url))
        return True, "Opened"

    def opener(url):
        calls.append(("default", url))
        return True, "Opened"

    monkeypatch.setattr(browsers, "LAUNCH", launch)
    monkeypatch.setattr(web, "OPENER", opener)
    return calls


def pc(monkeypatch, installed=(CHROME, EDGE, BRAVE), default="msedge", windows=()):
    monkeypatch.setattr(browsers, "INSTALLED", lambda: list(installed))
    monkeypatch.setattr(browsers, "DEFAULT", lambda: default)
    monkeypatch.setattr(browsers, "WINDOWS", lambda: list(windows))


def settings(**kw) -> SimpleNamespace:
    return SimpleNamespace(**{"web_browser": "", **kw})


def run(name: str, args: dict, ctx: SkillContext):
    return asyncio.run(REGISTRY[name].run(args, ctx))


def window(hwnd: int, app: str, title: str) -> SimpleNamespace:
    return SimpleNamespace(hwnd=hwnd, app=app, title=title, own=False, minimised=False)


# =========================================================================== which browser


@pytest.mark.parametrize("said, key", [("Chrome", "chrome"), ("google chrome", "chrome"), ("Edge", "msedge"),
                                       ("Microsoft Edge", "msedge"), ("brave browser", "brave"), ("بريف", "brave")])
def test_a_named_browser_is_used(monkeypatch, launched, said, key):
    pc(monkeypatch)
    result = run("web.open", {"url": "example.com", "browser": said}, SkillContext(settings=settings()))
    assert result.ok and launched == [(key, "https://example.com")]
    assert "the browser the user named" in result.summary and result.data["browser"]


def test_a_browser_that_is_not_installed_is_refused(monkeypatch, launched):
    pc(monkeypatch, installed=(CHROME, EDGE))
    result = run("web.open", {"url": "example.com", "browser": "Firefox"}, SkillContext(settings=settings()))
    assert not result.ok and not launched
    assert "Google Chrome" in result.error and "Microsoft Edge" in result.error


def test_without_a_name_the_windows_default_is_used(monkeypatch, launched):
    pc(monkeypatch, default="brave")
    result = run("web.open", {"url": "example.com"}, SkillContext(settings=settings()))
    assert result.ok and launched == [("brave", "https://example.com")]
    assert "Windows default" in result.summary


def test_an_unknown_default_goes_through_windows(monkeypatch, launched):
    pc(monkeypatch, default="")
    result = run("web.search", {"query": "cats"}, SkillContext(settings=settings()))
    assert result.ok and launched[0][0] == "default" and "default browser" in result.summary


def test_the_saved_browser_wins_over_the_default(monkeypatch, launched):
    pc(monkeypatch, default="msedge")
    result = run("web.open", {"url": "example.com"}, SkillContext(settings=settings(web_browser="chrome")))
    assert result.ok and launched == [("chrome", "https://example.com")]
    assert "browser for web tasks" in result.summary


def test_a_named_browser_wins_over_the_saved_one(monkeypatch, launched):
    pc(monkeypatch)
    run("web.open", {"url": "example.com", "browser": "brave"}, SkillContext(settings=settings(web_browser="chrome")))
    assert launched == [("brave", "https://example.com")]


def test_gmail_asks_when_it_is_not_clear_which_browser_is_signed_in(monkeypatch, launched):
    pc(monkeypatch, windows=[window(1, "chrome", "Weather - Google Chrome"), window(2, "brave", "News - Brave")])
    result = run("web.open", {"url": "https://mail.google.com"}, SkillContext(settings=settings()))
    assert not result.ok and not launched  # never the default on trust, never a silent pick
    assert result.data["ask_browser"] is True
    assert result.data["browsers"] == ["Google Chrome", "Microsoft Edge", "Brave"]
    assert "Gmail" in result.error and "Brave" in result.error
    assert "remember=true" in result.summary and "Never pick one yourself" in result.summary


def test_gmail_goes_where_gmail_is_already_open(monkeypatch, launched):
    pc(monkeypatch, windows=[window(1, "edge", "x"), window(2, "chrome", "Inbox (3) - Gmail - Google Chrome")])
    result = run("web.open", {"url": "https://mail.google.com"}, SkillContext(settings=settings()))
    assert result.ok and launched == [("chrome", "https://mail.google.com")]
    assert "already shows this site" in result.summary


def test_gmail_open_in_two_browsers_still_asks(monkeypatch, launched):
    pc(monkeypatch, windows=[window(1, "chrome", "Inbox - Gmail"), window(2, "brave", "Inbox - Gmail")])
    result = run("web.open", {"url": "https://mail.google.com"}, SkillContext(settings=settings()))
    assert not result.ok and result.data["ask_browser"] and not launched


def test_with_one_browser_there_is_nothing_to_ask(monkeypatch, launched):
    pc(monkeypatch, installed=(EDGE,))
    result = run("web.open", {"url": "https://mail.google.com"}, SkillContext(settings=settings()))
    assert result.ok and launched == [("msedge", "https://mail.google.com")]


def test_the_calendar_asks_too(monkeypatch, launched):
    from voxling.skills import events

    pc(monkeypatch)
    monkeypatch.setattr(events, "FRONT", lambda: None)
    result = run("web.calendar", {"action": "create", "date": "2026-12-20", "start": "10:00", "timezone": "UTC"},
                 SkillContext(settings=settings(), request="add it to my google calendar"))
    assert not result.ok and result.data["ask_browser"] and not launched


def test_the_answer_is_remembered_in_settings(monkeypatch, launched):
    pc(monkeypatch)
    saved = []
    monkeypatch.setattr(browsers, "SAVE", lambda s: saved.append(s.web_browser))
    s = settings()
    result = run("web.open", {"url": "https://mail.google.com", "browser": "Brave", "remember": True},
                 SkillContext(settings=s))
    assert result.ok and s.web_browser == "brave" and saved == ["brave"]
    assert "now saved as the browser for web tasks" in result.summary
    again = run("web.open", {"url": "https://mail.google.com"}, SkillContext(settings=s))
    assert again.ok and launched[-1] == ("brave", "https://mail.google.com")  # asked once, not every time


def test_a_name_without_remember_is_not_saved(monkeypatch, launched):
    pc(monkeypatch)
    monkeypatch.setattr(browsers, "SAVE", lambda s: pytest.fail("saved without being told to"))
    s = settings()
    run("web.open", {"url": "example.com", "browser": "chrome"}, SkillContext(settings=s))
    assert s.web_browser == ""


def test_in_a_private_conversation_the_answer_is_not_written(monkeypatch, launched):
    pc(monkeypatch)
    monkeypatch.setattr(browsers, "SAVE", lambda s: pytest.fail("a private conversation wrote the settings"))
    private.start()
    s = settings()
    result = run("web.open", {"url": "https://mail.google.com", "browser": "Chrome", "remember": True},
                 SkillContext(settings=s))
    assert result.ok and s.web_browser == "" and "private conversation" in result.summary
    run("web.open", {"url": "https://mail.google.com"}, SkillContext(settings=s))
    assert launched[-1][0] == "chrome"  # held for the conversation
    private.end()
    asked = run("web.open", {"url": "https://mail.google.com"}, SkillContext(settings=s))
    assert not asked.ok and asked.data["ask_browser"]  # and forgotten when it ends


def test_progids_and_names():
    assert browsers.key_for_progid("BraveHTML") == "brave"
    assert browsers.key_for_progid("ChromeHTML") == "chrome"
    assert browsers.key_for_progid("MSEdgeHTM") == "msedge"
    assert browsers.key_for_progid("FirefoxURL-308046B0AF4A39CB") == "firefox"
    assert browsers.key_for_progid("SomethingElse") == ""
    assert browsers.known_key("Mozilla Firefox") == "firefox" and browsers.known_key("notepad") == ""
    assert browsers.match("", [CHROME]) is None


def test_the_setting_only_holds_a_browser_key(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text('{"web_browser": "brave"}', encoding="utf-8")
    assert load_settings(p).web_browser == "brave"
    p.write_text('{"web_browser": "C:\\\\evil.exe --x"}', encoding="utf-8")
    assert load_settings(p).web_browser == ""


# =========================================================================== mailto without a mail app


def test_no_mail_app_means_no_windows_picker(monkeypatch, launched):
    monkeypatch.setattr(browsers, "MAIL_HANDLER", lambda: "")
    result = run("web.email", {"subject": "Deck"}, SkillContext(settings=settings()))
    assert not result.ok and not launched and result.data == {"mail_app": False}
    assert "Never choose one in that picker" in result.summary
    assert "web.mail_draft" in result.summary and "office.outlook_draft" in result.summary


# =========================================================================== web mail: a fake browser and file dialog


def ok(detail="done") -> ActionResult:
    return ActionResult(True, via="uia", detail=detail)


@dataclass
class FakeMail:
    """One browser window with a new email, and the Windows file dialog its attach button opens. As on a real
    PC, the dialog's "File name" combo box ignores text set through UI Automation; only its own edit, written
    by a window message (``fill_file_name``), takes the path."""
    title: str = "Compose Mail - Gmail - Google Chrome"
    app: str = "chrome"
    service: str = "gmail"
    dialog_takes_file: bool = True
    dialog_opens: bool = True
    file_box_works: bool = True
    chip_shows: bool = True
    menu_first: bool = False
    body_mentions: str = ""
    page_body: str = "Attached."  # what the address put in the body
    page_subject: str = "Deck"
    attach_buttons: int = 1
    # Which presses of the attach button open the dialog (or Outlook's menu), and from which press on: real
    # Gmail may ignore presses while it still loads its scripts, or (perhaps) take only some kinds of click.
    opens_with: tuple[str, ...] = ("invoke", "post_click", "mouse_click")
    ready_from: int = 1
    on_screen: bool = False  # the attach button has a place on the screen (it can be clicked)
    mouse_says: str = ""  # mouse_click's answer: "" clicked, "covered" / "not_front" not done
    hwnd: int = 100
    dialog_hwnd: int = 200
    dialog_open: bool = False
    menu_open: bool = False
    typed: str = ""
    cancelled: int = 0
    attached: list[str] = field(default_factory=list)
    acted: list[tuple[str, str]] = field(default_factory=list)
    presses: int = 0
    one_at_a_time: bool = False  # the file window takes one name only
    dialogs_used: int = 0  # file windows that took a name and closed
    open_before: bool = False  # an email of the user's that was open before a new one is asked for

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def windows(self):
        return [] if NOT_YET[0] and not self.open_before else [window(self.hwnd, self.app, self.title)]

    def elements(self, hwnd):
        if hwnd == self.dialog_hwnd:
            return [Element(1, "combobox", "File name:", value=self.typed, automation_id="1148"),
                    Element(2, "button", "Open", automation_id="1"),
                    Element(3, "button", "Cancel", automation_id="2")]
        name = "Attach files" if self.service == "gmail" else "Attach file"
        out = [Element(10, "button", "Send"), Element(11, "field", "Subject", value=self.page_subject),
               Element(9, "field", "Message Body", value=self.page_body)]
        rect = (480, 640, 24, 24) if self.on_screen else (0, 0, 0, 0)
        out += [Element(12 + i, "button", name, screen_rect=rect, automation_id=":r7" if i == 0 else "",
                        actions=frozenset({"invoke", "focus"})) for i in range(self.attach_buttons)]
        if self.body_mentions:
            out.append(Element(20, "text", f"Here is {self.body_mentions}"))
        if self.menu_open:
            out.append(Element(30, "menuitem", "Browse this computer"))
        if self.chip_shows:
            for i, f in enumerate(self.attached):
                out.append(Element(40 + i, "link", f"{f} (1 MB)"))
        return out

    def act(self, element, action, text=""):
        self.acted.append((element.name, action))
        assert element.name != "Send", "the email was sent"
        if element.name in ("Attach files", "Attach file"):
            self._press("invoke")
        elif element.name == "Browse this computer":
            self.menu_open, self.dialog_open = False, self.dialog_opens
        elif element.automation_id == "1148":
            return ActionResult(False, error="needs_drive", detail="did not accept the text")
        elif element.automation_id == "1" and self.dialog_takes_file:
            self.attached += self._named()
            self.dialog_open = False
        elif element.automation_id == "2":
            self.dialog_open = False
        return ok()

    def file_dialogs(self, hwnd):
        return [self.dialog_hwnd] if self.dialog_open and hwnd == self.hwnd else []

    def fill_file_name(self, dialog, text):
        if dialog != self.dialog_hwnd or not self.dialog_open or not self.file_box_works:
            return False
        self.typed = text
        return True

    def press_open(self, dialog):
        assert dialog == self.dialog_hwnd and self.dialog_open
        self.acted.append(("Open", "invoke"))
        if self.dialog_takes_file and self.typed:
            self.dialogs_used += 1
            self.attached += self._named()
            self.dialog_open = False
        return True

    def _named(self):
        """The files the File name box names: one path, or several in quotes (taken all at once, unless
        ``one_at_a_time``: then the window takes none of them, as an older file window does)."""
        import re as _re

        many = _re.findall(r'"([^"]+)"', self.typed)
        if many and self.one_at_a_time:
            return []
        return [Path(x).name for x in (many or [self.typed])]

    def cancel_dialog(self, dialog):
        self.acted.append(("Cancel", "invoke"))
        self.cancelled += 1
        self.dialog_open = False

    # The ways of pressing a button that are not UI Automation (recorded; they open what invoke would).
    def is_current(self, element):
        return True

    def top_windows(self):
        return {self.hwnd} | ({self.dialog_hwnd} if self.dialog_open else set())

    def window_kinds(self, hwnds):
        return ["#32770/chrome.exe" if h == self.dialog_hwnd else "Chrome_WidgetWin_1/chrome.exe" for h in hwnds]

    def post_click(self, hwnd, element):
        self.acted.append((element.name, "post_click"))
        self._press("post_click")
        return True

    def mouse_click(self, hwnd, element):
        if self.mouse_says:
            return self.mouse_says
        self.acted.append((element.name, "mouse_click"))
        self._press("mouse_click")
        return ""

    def _press(self, how):
        self.presses += 1
        if how not in self.opens_with or self.presses < self.ready_from:
            return
        if self.menu_first:
            self.menu_open = True
        else:
            self.dialog_open = self.dialog_opens


@pytest.fixture
def fast(monkeypatch):
    """Waiting costs no real time: the clock jumps with every sleep."""
    now = [0.0]
    monkeypatch.setattr(webmail, "CLOCK", lambda: now[0])
    monkeypatch.setattr(webmail, "SLEEP", lambda s: now.__setitem__(0, now[0] + s))
    return now


@pytest.fixture
def deck(tmp_path) -> Path:
    p = tmp_path / "تاريخ الخط العربي.pptx"
    p.write_bytes(b"PK\x03\x04deck")
    return p


def mail_ctx(tmp_path) -> SkillContext:
    return SkillContext(settings=settings(), home=tmp_path)


def test_gmail_attach_fills_the_file_dialog_and_reads_back_the_chip(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True and deck.name in result.seen
    assert fake.typed == str(deck.resolve())  # the full path, typed into the file-name box
    assert ("Attach files", "invoke") in fake.acted and ("Open", "invoke") in fake.acted
    assert not any(name == "Send" for name, _ in fake.acted) and "Not sent" in result.summary


def test_outlook_on_the_web_goes_through_its_menu(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail(title="Mail - Outlook - Microsoft Edge", app="msedge", service="outlook", menu_first=True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True
    assert ("Browse this computer", "invoke") in fake.acted


def test_no_chip_is_not_reported_as_attached(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail(chip_shows=False)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and result.verified is False and "does not show it as attached" in result.summary
    assert result.data["not_attached"] == [deck.name] and result.data["reason"] == "not_seen"


def test_the_file_name_in_the_body_is_not_a_chip(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail(chip_shows=False, body_mentions=deck.name)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and result.verified is False  # one mention before, one after: nothing new


def test_a_dialog_that_does_not_take_the_file_is_cancelled(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail(dialog_takes_file=False)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and "did not take the file" in result.error
    assert ("Cancel", "invoke") in fake.acted and not fake.dialog_open


def test_no_new_email_open(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail(title="YouTube - Google Chrome")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and "new email" in result.error and not fake.acted


def test_two_emails_being_written_is_not_guessed(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail(attach_buttons=2)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and not fake.acted


def test_missing_and_huge_files(monkeypatch, fast, tmp_path):
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("no file, no screen"))
    missing = run("web.mail_attach", {"attachments": [str(tmp_path / "nope.pptx")]}, mail_ctx(tmp_path))
    assert not missing.ok and "nope.pptx" in missing.error
    big = tmp_path / "big.zip"
    with open(big, "wb") as fh:
        fh.truncate(webmail.MAX_BYTES + 1)
    huge = run("web.mail_attach", {"attachments": [str(big)]}, mail_ctx(tmp_path))
    assert not huge.ok and "25 MB" in huge.error


def test_on_this_pc_only_nothing_is_uploaded(monkeypatch, fast, deck, tmp_path):
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("uploaded in private mode"))
    private.start(local=True)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and "upload" in result.error


def test_compose_urls():
    gmail = webmail.compose_url("gmail", {"to": ["sam@example.com"], "subject": "Deck & notes", "body": "Hi\nthere"})
    assert gmail.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=sam@example.com")
    assert "su=Deck%20%26%20notes" in gmail and "body=Hi%0Athere" in gmail
    outlook = webmail.compose_url("outlook", {"subject": "Deck"})
    assert outlook == "https://outlook.office.com/mail/deeplink/compose?subject=Deck"
    with pytest.raises(web.Refused):
        webmail.compose_url("gmail", {"to": ["a@b.co?bcc=evil@x.com"]})
    with pytest.raises(web.Refused):
        webmail.compose_url("gmail", {"subject": "a\nb"})


def test_mail_draft_opens_compose_in_the_chosen_browser_and_attaches(monkeypatch, fast, launched, deck, tmp_path):
    pc(monkeypatch, windows=[window(1, "brave", "Inbox - Gmail - Brave")])
    fake = FakeMail(app="brave", title="Compose Mail - Gmail - Brave")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"service": "gmail", "subject": "Deck", "body": "Attached.",
                                    "attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True
    assert launched[0][0] == "brave" and launched[0][1].startswith("https://mail.google.com/mail/?view=cm")
    assert "Brave" in result.summary and "Not sent" in result.summary
    assert not any(name == "Send" for name, _ in fake.acted)


def test_mail_draft_asks_for_the_browser_before_opening_anything(monkeypatch, fast, launched, deck, tmp_path):
    pc(monkeypatch)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("acted before the browser was known"))
    result = run("web.mail_draft", {"subject": "Deck", "attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and result.data["ask_browser"] and not launched


def test_mail_draft_that_does_not_load_says_so(monkeypatch, fast, launched, deck, tmp_path):
    pc(monkeypatch, installed=(CHROME,))
    fake = FakeMail(title="Sign in - Google Accounts - Google Chrome")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"subject": "Deck", "attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and result.data["draft_open"] and result.data["reason"] == "compose_not_ready"
    assert "NOT attached" in result.summary and "web.mail_attach" in result.summary
    assert len(launched) == 1 and not fake.acted


def test_web_mail_skills_are_screen_skills_and_in_the_catalogue():
    from voxling.core.access import _SCREEN_SKILLS
    from voxling.skills.runner import CATALOGUE_BUDGET, catalogue

    assert {"web.mail_draft", "web.mail_attach"} <= _SCREEN_SKILLS
    listing = catalogue(REGISTRY)
    assert len(listing.encode()) <= CATALOGUE_BUDGET
    assert "web.mail_draft(" in listing and "attachments" in listing


# =========================================================================== YouTube: the same tab


def address(url: str) -> list[Element]:
    return [Element(1, "field", "Address and search bar", value=url)]


@pytest.fixture
def screen(monkeypatch):
    """Voxling's own window in front; a Brave window behind it plays the video."""
    state = SimpleNamespace(front=WindowInfo(hwnd=1, app="voxling", title="Voxling"),
                            windows=[window(7, "brave", "Talk - YouTube - Brave")],
                            pages={7: address(f"youtube.com/watch?v={ID}")}, seeks=[], activated=[],
                            seek_answer=None, tabs={})
    monkeypatch.setattr(video, "FOREGROUND", lambda: state.front)
    monkeypatch.setattr(video, "WINDOWS", lambda: state.windows)
    monkeypatch.setattr(video, "ELEMENTS", lambda hwnd: state.pages.get(hwnd, []))

    def seek(app, title, seconds):
        state.seeks.append((app, title, seconds))
        return state.seek_answer

    def select(hwnd):
        answer = state.tabs.get(hwnd, ("none", ""))
        if answer[0] == "selected":
            state.pages[hwnd] = address(f"https://www.youtube.com/watch?v={ID}")
        return answer

    monkeypatch.setattr(video, "SEEK", seek)
    monkeypatch.setattr(video, "SELECT_TAB", select)
    monkeypatch.setattr(video, "ACTIVATE", lambda hwnd: state.activated.append(hwnd) or True)
    return state


def time_call(args):
    return asyncio.run(REGISTRY["web.video_time"].run(args, SkillContext(settings=settings())))


def test_seek_moves_the_playing_tab_in_place(screen):
    screen.seek_answer = {"state": "tried", "accepted": True, "position": 600.4, "age": 0.3, "playing": True,
                          "end": 1800}
    result = time_call({"at": "minute 10"})
    assert result.ok and result.verified is True and "lines" not in result.data
    assert screen.seeks == [("brave", "Talk - YouTube - Brave", 600)]
    assert not screen.activated and "not reloaded" in result.summary


def test_when_seeking_is_not_taken_the_same_tab_is_reloaded(screen):
    screen.seek_answer = {"state": "cannot", "end": 1800}
    result = time_call({"at": "10:00"})
    assert result.ok and result.verified is None
    assert screen.activated == [7]  # that window, brought to the front for the lines
    assert result.data["lines"][0] == "press ctrl+l" and len(result.data["lines"]) == 3
    assert not any("ctrl+t" in line or "ctrl+w" in line for line in result.data["lines"])
    assert "Brave tab that already shows it" in result.summary and "close a tab" in result.summary


def test_a_stale_position_is_not_trusted(screen):
    screen.seek_answer = {"state": "tried", "accepted": True, "position": 42.0, "age": 900, "playing": True}
    result = time_call({"at": "10:00"})
    assert result.verified is None and "lines" in result.data


def test_past_the_end_is_refused(screen):
    screen.seek_answer = {"state": "past_end", "end": 300}
    result = time_call({"at": "minute 10"})
    assert not result.ok and "5:00" in result.error and not screen.activated


def test_the_video_in_another_tab_is_selected_not_reopened(screen):
    screen.windows = [window(7, "brave", "Weather - Brave")]
    screen.pages = {7: address("weather.example")}
    screen.tabs = {7: ("selected", "Talk - YouTube")}
    screen.seek_answer = {"state": "tried", "accepted": True, "position": 600, "age": 0, "playing": False}
    result = time_call({"at": "10:00"})
    assert result.ok and result.verified is True and screen.seeks[0][1] == "Talk - YouTube"


def test_two_youtube_tabs_are_not_guessed(screen):
    screen.windows = [window(7, "brave", "Weather - Brave")]
    screen.pages = {7: address("weather.example")}
    screen.tabs = {7: ("several", "")}
    result = time_call({"at": "10:00"})
    assert not result.ok and "More than one YouTube tab" in result.error and not screen.seeks


def test_the_video_in_front_still_wins(screen):
    screen.front = WindowInfo(hwnd=9, app="chrome", title="Other - YouTube - Google Chrome")
    screen.pages[9] = address("youtube.com/watch?v=aaaaaaaaaaa")
    result = time_call({"at": "1:00"})
    assert screen.seeks[0][:2] == ("chrome", "Other - YouTube - Google Chrome")
    assert "aaaaaaaaaaa" in result.data["url"] and not screen.activated  # already in front


def test_the_summary_finds_the_video_behind_voxlings_window(screen):
    tab = video.find_video()
    assert tab.video.id == ID and tab.hwnd == 7 and not tab.front
    assert not screen.seeks and not screen.activated  # finding it changes nothing


def test_no_youtube_anywhere(screen):
    screen.windows = []
    with pytest.raises(web.Refused) as err:
        video.find_video(switch=True)
    assert err.value.message == video.NO_BROWSER


def test_the_seek_script_never_holds_the_title_as_code(monkeypatch):
    from voxling.skills import system

    scripts = []
    monkeypatch.setattr(system, "powershell_json", lambda script, **kw: scripts.append(script) or None)
    title = "x'; Remove-Item -Recurse C:\\ ; '"
    assert video._seek_windows("brave", title, 600) is None
    assert "Remove-Item" not in scripts[0]
    assert base64.b64encode(title.encode()).decode() in scripts[0] and "[long]6000000000" in scripts[0]
    assert video._seek_windows("notabrowser", title, 600) is None and len(scripts) == 1


def test_the_seek_script_parses(tmp_path):
    """The PowerShell parser reads the script without running it (nothing is seeked)."""
    if os.name != "nt":
        pytest.skip("needs Windows PowerShell")
    import subprocess

    script = (video._PS_SEEK.replace("__TITLE__", "eA==").replace("__APPS__", "'brave'")
              .replace("__TICKS__", "10"))
    path = tmp_path / "seek.ps1"
    path.write_text("function Await($a, $b) {}\n" + script, encoding="utf-8-sig")
    check = ("$e = $null; [System.Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null, [ref]$e) "
             "| Out-Null; $e.Count" % str(path).replace("'", "''"))
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", check],
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "0", out.stdout + out.stderr


# =========================================================================== attaching for real (v0.4.0 report)
# Voxling made a deck, asked which browser, then web.mail_attach failed three times: UI Automation cannot write
# the Windows Open dialog's "File name" combo box, so the skill closed the dialog. The model then fell back to
# act steps and pasted the deck's path into Gmail's To box.


def test_the_path_goes_only_into_the_dialogs_own_file_name_box(monkeypatch, fast, deck, tmp_path, caplog):
    fake = FakeMail()  # its combo box ignores UI Automation text, like the real dialog
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert result.ok and result.verified is True and fake.attached == [deck.name]
    assert fake.typed == str(deck.resolve())
    assert not any(action == "set_value" for _name, action in fake.acted)  # nothing typed in the browser
    assert "web.mail_attach: ok=True verified=True" in caplog.text and deck.name not in caplog.text


def test_a_file_dialog_left_open_is_cancelled_not_filled(monkeypatch, fast, deck, tmp_path):
    fake = FakeMail(dialog_open=True)  # e.g. the model clicked the paperclip itself first
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert fake.acted[0] == ("Cancel", "invoke")
    assert ("Attach files", "invoke") in fake.acted and result.ok and result.verified is True


@pytest.mark.parametrize("setup, reason", [
    ({"dialog_opens": False}, "no_dialog"),
    ({"file_box_works": False}, "no_file_box"),
    ({"dialog_takes_file": False}, "file_not_taken"),
    ({"chip_shows": False}, "not_seen"),
    ({"attach_buttons": 0}, "no_compose"),
])
def test_a_failed_attachment_is_honest_and_offers_the_folder(monkeypatch, fast, deck, tmp_path, caplog, setup,
                                                              reason):
    fake = FakeMail(**setup)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    result = run("web.mail_attach", {"attachments": [str(deck)]}, mail_ctx(tmp_path))
    assert not result.ok and result.verified is not True and result.data["reason"] == reason
    assert f"reason={reason}" in caplog.text
    assert not fake.dialog_open  # a dialog it opened is never left open
    if reason != "no_compose":
        assert "NOT attached" in result.summary and "files.reveal" in result.summary
        assert "never into To, Cc, Bcc or Subject" in result.summary
        assert result.data["reveal"] == str(deck.resolve())
        assert "not attached" in str(result.error) and "folder" in str(result.error)
    assert not any(name == "Send" for name, _ in fake.acted)


def test_mail_draft_says_the_email_is_open_when_attaching_fails(monkeypatch, fast, launched, deck, tmp_path):
    pc(monkeypatch, windows=[window(1, "brave", "Inbox - Gmail - Brave")])
    fake = FakeMail(app="brave", title="Compose Mail - Gmail - Brave", dialog_opens=False)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"service": "gmail", "subject": "Deck", "attachments": [str(deck)]},
                 mail_ctx(tmp_path))
    assert not result.ok and result.data["draft_open"] and result.data["reason"] == "no_dialog"
    assert result.summary.startswith("Opened a new Gmail email in Brave")
    assert "did not open" in result.summary and "do not open another email" in result.summary
    assert result.data["browser"] == "Brave" and len(launched) == 1


@pytest.mark.parametrize("field, value", [
    ("to", [r"C:\Users\sam\Documents\Deck.pptx"]),
    ("cc", ["Deck.pptx"]),
    ("bcc", ["sam@example.com", r"\\server\share\deck.pptx"]),
    ("subject", r"C:\Users\sam\Documents\Deck.pptx"),
    ("subject", "Deck.pptx"),
])
def test_mail_draft_never_puts_a_path_in_a_recipient_or_the_subject(monkeypatch, fast, launched, deck, tmp_path,
                                                                    field, value):
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("acted on a path in a mail field"))
    result = run("web.mail_draft", {"service": "gmail", field: value, "attachments": [str(deck)]},
                 mail_ctx(tmp_path))
    assert not result.ok and "web.mail_attach" in str(result.error) and not launched


def test_ordinary_recipients_and_subjects_still_go_through():
    url = webmail.compose_url("gmail", {"to": ["sam@example.com", "kim@site.zip"], "subject": "Q3 deck, v1.2"})
    assert "to=sam@example.com,kim@site.zip" in url and "su=Q3%20deck,%20v1.2" in url


# ---- the act layer: the model's own steps cannot put a path in To, Cc, Bcc or Subject either

from voxling.core.commands import parse_line  # noqa: E402
from voxling.core.safety import PATH_IN_MAIL_FIELD, SafetyGate, is_mail_field, looks_like_path  # noqa: E402
from voxling.core.types import WindowInfo  # noqa: E402

GMAIL_COMPOSE = WindowInfo(hwnd=5, app="brave", title="Compose Mail - sam@example.com - Gmail - Brave")
OUTLOOK_APP = WindowInfo(hwnd=6, app="OUTLOOK", title="Untitled - Message (HTML)")
DECK = r"C:\Users\sam\Documents\Deck One.pptx"


@pytest.mark.parametrize("line", [f'type #3 "{DECK}"', f'paste #3 "{DECK}"', 'paste #3 "Deck One.pptx"'])
@pytest.mark.parametrize("window, name, role", [
    (GMAIL_COMPOSE, "To recipients", "combobox"),
    (GMAIL_COMPOSE, "Cc recipients", "combobox"),
    (GMAIL_COMPOSE, "Subject", "field"),
    (OUTLOOK_APP, "To", "field"),
    (OUTLOOK_APP, "Bcc", "field"),
    (OUTLOOK_APP, "Subject:", "field"),
    (WindowInfo(hwnd=7, app="msedge", title="Mail - Outlook"), "Add a subject", "field"),
    (WindowInfo(hwnd=7, app="chrome", title="Gmail"), "المستلمون", "combobox"),
])
def test_the_gate_refuses_a_path_in_a_mail_field(line, window, name, role):
    element = Element(3, role, name)
    for mode in ("background", "drive"):
        verdict = SafetyGate().check(parse_line(line), mode=mode, element=element, window=window)
        assert verdict.decision == "deny" and verdict.reason == PATH_IN_MAIL_FIELD
        # Allow everything and "Ask before risky actions" off do not lift it
        assert SafetyGate(allow_all=True).check(parse_line(line), mode=mode, element=element,
                                                window=window).decision == "deny"
        assert SafetyGate(confirmations=False).check(parse_line(line), mode=mode, element=element,
                                                     window=window).decision == "deny"


def test_the_gate_still_allows_addresses_bodies_and_other_to_boxes():
    gate = SafetyGate()
    to = Element(3, "combobox", "To recipients")
    body = Element(4, "field", "Message Body")
    assert gate.check(parse_line('type #3 "sam@example.com"'), mode="background", element=to,
                      window=GMAIL_COMPOSE).decision == "allow"
    assert gate.check(parse_line(f'paste #4 "{DECK}"'), mode="background", element=body,
                      window=GMAIL_COMPOSE).decision == "allow"
    elsewhere = WindowInfo(hwnd=8, app="robocopygui", title="Copy files")
    assert gate.check(parse_line(f'type #3 "{DECK}"'), mode="background", element=Element(3, "field", "To"),
                      window=elsewhere).decision == "allow"


def test_what_looks_like_a_path():
    assert all(looks_like_path(t) for t in (DECK, "D:/decks/q3.pdf", "~/deck.pptx", "file:///C:/x.docx",
                                            "Deck One.pptx", "sam@example.com, C:\\x\\deck.pptx"))
    assert not any(looks_like_path(t) for t in ("sam@example.com", "kim@site.zip; lee@site.md", "Q3 deck v1.2",
                                                "Re: plans for 2027", ""))
    assert is_mail_field(Element(1, "combobox", "To recipients"), None)  # the name says it, whatever the window
    assert not is_mail_field(Element(1, "button", "To recipients"), GMAIL_COMPOSE)
    copy = WindowInfo(hwnd=9, app="explorer", title="Copy items")
    assert not is_mail_field(Element(1, "field", "Destination folder"), copy)  # a path belongs there
    assert is_mail_field(Element(1, "combobox", "Destinatarios"), None)
