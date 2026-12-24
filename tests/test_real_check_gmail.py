"""The guard of ``scripts/real_checks/gmail_draft.py``, on a made-up screen.

That check runs in the user's real Gmail, under their limits: nothing is sent, and nothing that existed before is
opened, changed or deleted. These tests never run the check itself (``--real`` refuses under pytest): they try what
its guard lets through and what it stops, and what it discards at the end."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.core.types import Element
from voxling.skills import browsers, webmail

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "real_checks" / "gmail_draft.py"
SUBJECT = "Voxling test 1A2B3C4D"
OURS, OTHER = 101, 202
SECRET = "Dana's salary review"


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("real_check_gmail_draft", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.load()
    return module


def compose(subject: str, *more: Element, discard: bool = True) -> list[Element]:
    """What a Gmail window with one email being written shows."""
    parts = [Element(1, "combobox", "To recipients", "", screen_rect=(10, 10, 400, 20)),
             Element(2, "field", "Subject", subject, screen_rect=(10, 40, 400, 20)),
             Element(3, "field", "Message Body", "", screen_rect=(10, 70, 700, 300)),
             Element(4, "button", "Send \u202a(Ctrl-Enter)\u202c", screen_rect=(10, 400, 60, 30)),
             Element(5, "button", "Attach files", screen_rect=(100, 400, 20, 20)),
             # the page itself and the browser's tab over it: both carry the title, with the user's own address in it
             Element(7, "document", "Compose Mail - me@example.com - Gmail", screen_rect=(0, 0, 1000, 800)),
             Element(8, "tab", "Compose Mail - me@example.com - Gmail", screen_rect=(0, -40, 200, 30))]
    if discard:
        parts.append(Element(6, "button", "Discard draft \u202a(Ctrl-Shift-D)\u202c", screen_rect=(700, 400, 20, 20)))
    return [*parts, *more]


class Screen:
    """The real screen calls, made up: browser windows by handle, and a list of everything that changed something."""

    def __init__(self) -> None:
        self.wins: dict[int, tuple[str, list[Element]]] = {}
        self.done: list[tuple] = []
        self.dialogs: dict[int, list[int]] = {}
        self.opened: list[str] = []
        self.search_rows: list[Element] = []

    def show(self, hwnd: int, title: str, elements: list[Element]) -> None:
        self.wins[hwnd] = (title, elements)

    def title_of(self, hwnd: int) -> str:
        return self.wins.get(hwnd, ("", []))[0]

    def launcher(self, _browser, url: str) -> tuple[bool, str]:
        self.opened.append(url)
        if "#search/" in url:
            asked = url.split("#search/")[1].replace("%3A", ":")
            self.show(303, "Search results - Gmail", [Element(1, "combobox", "Search mail", asked), *self.search_rows])
        return True, "Opened"

    def __call__(self) -> "Screen":
        return self

    def __enter__(self) -> "Screen":
        return self

    def __exit__(self, *_exc) -> None:
        pass

    def windows(self):
        return [SimpleNamespace(hwnd=h, title=t, app="chrome") for h, (t, _e) in self.wins.items()]

    def elements(self, hwnd: int):
        return list(self.wins.get(hwnd, ("", []))[1])

    def act(self, element, action, text=""):
        self.done.append(("act", action, element.name))
        if action == "set_value":
            element.value = text
        if action == "invoke" and element.name.startswith("Discard"):
            for hwnd, (title, elements) in list(self.wins.items()):
                if any(e is element for e in elements):  # that very button: another email has one that reads the same
                    self.show(hwnd, title, [])
        return SimpleNamespace(ok=True, sent=True)

    def post_ctrl_key(self, hwnd, letter):
        self.done.append(("key", hwnd, "ctrl+" + letter))
        return True

    def post_ctrl_insert(self, hwnd):
        self.done.append(("key", hwnd, "ctrl+insert"))
        return True

    def post_clear(self, hwnd):
        self.done.append(("key", hwnd, "delete"))
        return True

    def post_direction(self, hwnd, rtl):
        self.done.append(("key", hwnd, "ctrl+shift"))
        return True

    def post_click(self, hwnd, element):
        self.done.append(("click", hwnd, element.name))
        return True

    def mouse_click(self, hwnd, element):
        self.done.append(("mouse", hwnd, element.name))
        return ""

    def select_text(self, element):
        self.done.append(("select", element.name))
        return True

    def caret_start(self, element):
        self.done.append(("caret", element.name))
        return True

    def file_dialogs(self, hwnd):
        return list(self.dialogs.get(hwnd, []))

    def popups(self, dialog):
        return []

    def fill_file_name(self, dialog, text):
        self.done.append(("file name", dialog, text))
        return True

    def press_open(self, dialog):
        self.done.append(("open", dialog))
        return True

    def cancel_dialog(self, dialog):
        self.done.append(("cancel", dialog))

    def clipboard_save(self):
        return "what the user had"

    def clipboard_put(self, text, html, rtl):
        self.done.append(("clipboard put",))
        return 7

    def clipboard_restore(self, saved, seq):
        self.done.append(("clipboard back", saved))
        return True


@pytest.fixture
def screen():
    made = Screen()
    made.show(OTHER, "Inbox - Gmail", compose("Quarterly numbers", Element(9, "link", SECRET)))
    made.show(OURS, "Compose Mail - Gmail", compose(SUBJECT))
    return made


@pytest.fixture
def alone(screen):
    """No email is being written anywhere when the check starts: the other Gmail window shows the inbox."""
    screen.show(OTHER, "Inbox - Gmail", [Element(1, "link", SECRET), Element(2, "button", "Compose")])
    return screen


@pytest.fixture
def guard(check, screen, tmp_path):
    made = check.Guard(screen, screen.launcher, SUBJECT, tmp_path, screen.title_of)
    made.__enter__()
    yield made
    made.__exit__(None, None, None)


def pinned(guard):
    assert [int(w.hwnd) for w in guard.windows()] == [OURS]
    return {e.name.split(" \u202a")[0]: e for e in guard.elements(OURS)}


def stopped(check, guard, code: str, call, *args):
    with pytest.raises(check.Stop) as stop:
        call(*args)
    assert stop.value.code == code and guard.stopped, (stop.value.code, guard.stopped)


# --------------------------------------------------------------------------- nothing without the flag


def test_without_the_flag_nothing_is_done(check, monkeypatch, capsys):
    monkeypatch.setattr(browsers, "LAUNCH", lambda *a: pytest.fail("an address was opened"))
    ui = webmail.MAIL_UI
    assert check.main([]) == 0
    said = capsys.readouterr().out
    assert "Nothing was done" in said and "discard" in said and webmail.MAIL_UI is ui


def test_the_real_run_refuses_under_pytest(check, monkeypatch, capsys):
    monkeypatch.setattr(browsers, "LAUNCH", lambda *a: pytest.fail("an address was opened"))
    assert check.main(["--real"]) == 2
    assert "never runs under pytest" in capsys.readouterr().err


def test_every_screen_call_of_the_skills_goes_through_the_guard(check):
    """A screen call the skills gain later must be given a rule here before the check can use it."""
    calls = {name for name in vars(webmail.MailUI) if not name.startswith("_")}
    assert calls <= set(vars(check.Guard)), sorted(calls - set(vars(check.Guard)))


# --------------------------------------------------------------------------- which addresses are opened


def test_only_the_new_email_and_the_search_for_it_are_opened(check, guard, screen):
    compose_url = webmail.compose_url("gmail", {"subject": SUBJECT, "body": check.BODY})
    assert guard.kind_of(compose_url) == "compose", "the address the skill makes for this draft: subject only"
    assert guard.kind_of(webmail.compose_url("gmail", {"subject": SUBJECT, "to": ["someone@example.com"]})) == ""
    assert guard.kind_of(webmail.compose_url("gmail", {"subject": SUBJECT, "bcc": ["someone@example.com"]})) == ""
    assert guard.kind_of(webmail.compose_url("gmail", {"subject": "Another subject"})) == ""
    assert guard.kind_of(compose_url.replace("mail.google.com", "mail.example.com")) == ""
    assert guard.kind_of("https://mail.google.com/mail/#inbox") == ""
    stopped(check, guard, "address", guard.launch, None, guard.search_url)  # the search comes only after the discarding
    assert screen.opened == []


def test_a_second_new_email_is_never_opened(check, guard, screen, alone):
    url = webmail.compose_url("gmail", {"subject": SUBJECT})
    screen.wins.pop(OURS)  # nothing of this run is open yet
    assert guard.launch(None, url) == (True, "Opened")
    stopped(check, guard, "address", guard.launch, None, url)
    assert screen.opened == [url]


@pytest.mark.parametrize("title", ["Inbox - Gmail", "Compose Mail - Gmail", "Quarterly numbers - Gmail"])
def test_nothing_is_opened_while_another_email_is_being_written(check, guard, screen, title):
    """The user's rule: nothing that exists is edited or deleted. An email of theirs in a tab that shows, or popped
    out into a window of its own: the check stops before it opens its address, and touches nothing."""
    screen.wins.pop(OURS)
    screen.show(OTHER, title, compose("Quarterly numbers", Element(9, "link", SECRET)))
    stopped(check, guard, "other_email_open", guard.launch, None, webmail.compose_url("gmail", {"subject": SUBJECT}))
    assert screen.opened == [] and screen.done == [] and guard.launches == []
    assert guard.refused[-1]["windows"] == 1 and "Quarterly" not in json.dumps(guard.refused)


def test_an_email_being_answered_counts_as_one_being_written(check, guard, screen):
    """A reply box in an open conversation: a body to write in, with other names around it."""
    screen.wins.pop(OURS)
    screen.show(OTHER, "Quarterly numbers - Gmail", [Element(3, "field", "Message Body", "Thanks, I will"),
                                                     Element(4, "button", "Send")])
    stopped(check, guard, "other_email_open", guard.launch, None, webmail.compose_url("gmail", {"subject": SUBJECT}))
    assert screen.opened == [] and screen.done == []


# --------------------------------------------------------------------------- which email is touched


def test_the_skills_see_only_the_window_with_this_runs_subject(check, guard, screen):
    """Without the guard the skill takes the first Gmail window with an attach button: an email of the user's."""
    assert webmail._compose_window(screen, "gmail") == (OTHER, "gmail")
    assert webmail._compose_window(guard, "gmail") == (OURS, "gmail")
    assert guard.pinned == OURS and guard.facts["other_compose_seen"] == 1
    assert screen.done == []


def test_two_drafts_with_the_subject_stop_the_check(check, guard, screen):
    screen.show(OTHER, "Compose Mail - Gmail", compose(SUBJECT))
    stopped(check, guard, "several", guard.windows)
    assert not guard.pinned and screen.done == []


def test_a_recipient_showing_stops_the_check_before_any_key(check, guard, screen):
    screen.show(OURS, "Compose Mail - Gmail", compose(SUBJECT, Element(8, "option", "someone@example.com")))
    stopped(check, guard, "recipient", guard.windows)
    assert guard.refused[-1]["roles"] == ["option"] and "example" not in json.dumps(guard.refused)
    stopped(check, guard, "recipient", guard.post_ctrl_key, OURS, "v")
    assert screen.done == []


def test_a_recipient_the_skill_itself_would_not_see_stops_the_check_too(check, guard, screen):
    """The page reader calls a list item a "row": the skill's own reading looks for "option" and misses it."""
    chip = Element(9, "row", "Someone (someone@example.com)", screen_rect=(60, 12, 120, 16))
    screen.show(OURS, "Compose Mail - Gmail", compose(SUBJECT, chip))
    assert "recipients_shown" not in webmail.read_compose(screen, OURS, "gmail", direction=False)
    stopped(check, guard, "recipient", guard.windows)
    assert guard.refused[-1]["roles"] == ["row"] and screen.done == []


def test_an_address_that_is_no_recipient_does_not_stop_the_check(check, guard, screen):
    """The user's own address in the page's title and the browser's tab, and one in a signature under the subject."""
    under = Element(9, "link", "me@example.com", screen_rect=(10, 300, 120, 16))
    screen.show(OURS, "Compose Mail - me@example.com - Gmail", compose(SUBJECT, under))
    assert pinned(guard) and guard.post_ctrl_key(OURS, "v") and not guard.stopped


# What the real Gmail showed on 24 Dec 2026: the check stopped at its first look, for "a To box and a button".
# The stand-ins had a plain To box and nothing of the account's above it.

TITLE = "Compose Mail - me@example.com - Gmail"
ACCOUNT = Element(20, "button", "\u062d\u0633\u0627\u0628 Google: Me (me@example.com)", screen_rect=(900, 0, 30, 8))
FROM = Element(21, "button", "Me <me@example.com>", screen_rect=(60, 0, 200, 8))


def real_like(*more: Element, to: str = "collapsed") -> list[Element]:
    """The new email as the app's reader gives it: a box that opens a list reads as its state when it is empty."""
    parts = compose(SUBJECT, *more)
    parts[0].value = to
    return parts


@pytest.mark.parametrize("to", ["collapsed", "expanded"])
def test_the_empty_to_box_of_the_real_page_is_no_recipient(check, guard, screen, to):
    screen.show(OURS, TITLE, real_like(to=to))
    assert pinned(guard) and guard.post_ctrl_key(OURS, "v") and not guard.stopped
    shows = webmail.read_compose(screen, OURS, "gmail", direction=False)
    assert shows["to"] == "" and "recipients_shown" not in shows, shows


def test_text_in_the_to_box_is_a_recipient_whatever_the_reader_adds_to_it(check, guard, screen):
    screen.show(OURS, TITLE, real_like(to="someone@example.com, expanded"))
    assert webmail.read_compose(screen, OURS, "gmail", direction=False)["to"] == "someone@example.com"
    stopped(check, guard, "recipient", guard.windows)
    assert guard.refused[-1]["roles"] == ["combobox", "to box"] and "example" not in json.dumps(guard.refused)


@pytest.mark.parametrize("own", [ACCOUNT, FROM], ids=["the account's button", "the From line"])
def test_the_accounts_own_address_above_the_to_line_is_no_recipient(check, guard, screen, own):
    screen.show(OURS, TITLE, real_like(own))
    assert pinned(guard) and guard.post_ctrl_key(OURS, "v") and not guard.stopped
    assert guard.facts["own_address_passed_over"] == 1
    assert "recipients_shown" not in webmail.read_compose(screen, OURS, "gmail", direction=False)


def test_the_users_own_address_in_the_to_line_is_a_recipient(check, guard, screen):
    """An email to oneself: the same address, where recipients stand."""
    chip = Element(21, "button", "Me <me@example.com>", screen_rect=(60, 12, 120, 16))
    screen.show(OURS, TITLE, real_like(chip))
    assert webmail.read_compose(screen, OURS, "gmail", direction=False)["recipients_shown"] == ["me@example.com"]
    stopped(check, guard, "recipient", guard.windows)
    assert guard.refused[-1]["roles"] == ["button"] and screen.done == []


def test_the_accounts_own_is_known_again_when_the_page_is_scrolled(check, guard, screen):
    """In a hidden Chrome the stand-in scrolled as the files were attached: the From line had no place any more."""
    screen.show(OURS, TITLE, real_like(FROM))
    assert pinned(guard)
    gone = Element(21, "button", FROM.name)  # out of sight: no place
    screen.show(OURS, TITLE, real_like(gone))
    assert guard.elements(OURS) and guard.post_ctrl_key(OURS, "v") and not guard.stopped
    assert guard.facts["own_address_known_by"] == ["seen", "title"]


def test_an_address_with_no_place_that_was_never_seen_as_the_accounts_own_is_a_recipient(check, guard, screen):
    screen.show(OURS, TITLE, real_like(Element(21, "button", FROM.name)))
    stopped(check, guard, "recipient", guard.windows)
    assert guard.refused[-1]["what"][0]["where"] == "not known"


def test_another_address_above_the_to_line_is_a_recipient_and_the_stop_says_what_it_was(check, guard, screen):
    other = Element(21, "button", "Other <other@example.com>", screen_rect=(60, 0, 200, 8))
    screen.show(OURS, TITLE, real_like(other))
    assert webmail.read_compose(screen, OURS, "gmail", direction=False)["recipients_shown"] == ["other@example.com"]
    stopped(check, guard, "recipient", guard.windows)
    told = guard.refused[-1]
    assert told["roles"] == ["button"] and "example" not in json.dumps(told) and "Other" not in json.dumps(told)
    assert told["what"] == [{"role": "button", "where": "above the To line", "the_accounts_own_address": False,
                             "the_title_names_an_account": True, "can": []}]


def test_an_address_above_the_to_line_counts_when_no_title_says_whose_it_is(check, guard, screen):
    parts = real_like(FROM)
    for part in parts:
        if part.role in ("document", "tab"):
            part.name = "Compose Mail - Gmail"
    screen.show(OURS, "Compose Mail - Gmail", parts)
    stopped(check, guard, "recipient", guard.windows)
    assert guard.refused[-1]["what"][0]["the_title_names_an_account"] is False


def test_the_check_says_when_the_body_first_showed(check, guard, screen):
    parts = real_like()
    late = [p for p in parts if p.name != "Message Body"]
    screen.show(OURS, TITLE, late)
    assert pinned(guard) and guard.facts["body_shown_at_pin"] == 0 and guard.facts["fields_under_the_subject_at_pin"] == 0
    assert "body_first_shown_after_s" not in guard.facts
    screen.show(OURS, TITLE, parts)
    guard.elements(OURS)
    assert guard.facts["body_first_shown_after_s"] >= 0


def test_a_window_that_shows_something_else_now_gets_no_key(check, guard, screen):
    pinned(guard)
    assert guard.post_ctrl_key(OURS, "v") is True
    screen.show(OURS, "Inbox - Gmail", compose("Quarterly numbers"))  # another tab came to the front
    stopped(check, guard, "not_ours", guard.post_ctrl_key, OURS, "v")
    stopped(check, guard, "not_ours", guard.post_clear, OURS)
    assert screen.done == [("key", OURS, "ctrl+v")]


def timed(check, screen, tmp_path):
    now = [100.0]
    guard = check.Guard(screen, screen.launcher, SUBJECT, tmp_path, screen.title_of, clock=lambda: now[0])
    return guard, now


def test_a_title_that_stayed_the_same_is_no_proof(check, screen, tmp_path):
    """Every email being written in Gmail may have the same title. Another one in that window (the user's own, in
    the tab that came to the front) got this run's keys while the title did not change (as before 24 Dec 2026)."""
    guard, now = timed(check, screen, tmp_path)
    with guard:
        pinned(guard)
        assert guard.post_ctrl_key(OURS, "a") is True
        screen.show(OURS, "Compose Mail - Gmail", compose("Quarterly numbers"))  # the same title, another email
        now[0] += check.SEEN_S + 0.1
        stopped(check, guard, "not_ours", guard.post_ctrl_key, OURS, "v")
        stopped(check, guard, "not_ours", guard.post_clear, OURS)
        with pytest.raises(check.Stop):
            guard.act(screen.elements(OURS)[4], "invoke")
    assert screen.done == [("key", OURS, "ctrl+a")]


def test_the_page_is_looked_at_again_before_a_key_unless_it_was_seen_just_now(check, screen, tmp_path):
    guard, now = timed(check, screen, tmp_path)
    with guard:
        pinned(guard)
        looks = guard.facts["looks"]
        assert guard.post_ctrl_key(OURS, "a") and guard.facts["looks"] == looks, "seen a moment ago: no second look"
        now[0] += check.SEEN_S + 0.1
        assert guard.post_ctrl_key(OURS, "c") and guard.facts["looks"] == looks + 1, "an older sight is not trusted"
        assert guard.post_ctrl_key(OURS, "v") and guard.facts["looks"] == looks + 1
    assert guard.facts["trusted_by_title"] == 0 and guard.facts["looked_again"] == 1


def test_a_title_that_holds_this_runs_code_is_trusted(check, screen, tmp_path):
    """Where Gmail puts the subject in the window's title, no look is needed between two keys."""
    guard, now = timed(check, screen, tmp_path)
    screen.show(OURS, f"{SUBJECT} - Gmail", compose(SUBJECT))
    with guard:
        pinned(guard)
        looks = guard.facts["looks"]
        now[0] += 30.0
        assert guard.post_ctrl_key(OURS, "a") and guard.post_ctrl_key(OURS, "v")
        assert guard.facts["looks"] == looks and guard.facts["trusted_by_title"] == 2 and guard.facts["title_holds_the_code"]
        screen.show(OURS, "Inbox - Gmail", compose("Quarterly numbers"))
        stopped(check, guard, "not_ours", guard.post_ctrl_key, OURS, "v")


def test_keys_go_only_to_that_window_and_none_can_reach_send(check, guard, screen):
    pinned(guard)
    for letter in "acvz":
        assert guard.post_ctrl_key(OURS, letter)
    assert guard.post_ctrl_insert(OURS) and guard.post_clear(OURS) and guard.post_direction(OURS, True)
    assert dict(guard.keys) == {"ctrl+a": 1, "ctrl+c": 1, "ctrl+v": 1, "ctrl+z": 1, "ctrl+insert": 1,
                                "delete, backspace": 1, "ctrl+shift": 1}
    before = list(screen.done)
    stopped(check, guard, "key", guard.post_ctrl_key, OURS, "\r")  # Ctrl+Enter sends in Gmail
    assert screen.done == before
    assert not any(hasattr(check.Guard, name) for name in ("press", "type_text", "send_keys", "post_key", "post_enter"))


def test_a_key_for_another_window_is_refused(check, guard, screen):
    pinned(guard)
    stopped(check, guard, "not_ours", guard.post_ctrl_key, OTHER, "v")
    assert screen.done == []


def test_send_is_never_pressed_and_only_the_named_buttons_are(check, guard, screen):
    parts = pinned(guard)
    assert guard.act(parts["Message Body"], "focus").ok and guard.act(parts["Attach files"], "invoke").ok
    assert guard.pressed == [("invoke", "attach")]
    before = list(screen.done)
    for call, code in ((lambda: guard.act(parts["Send"], "invoke"), "send_control"),):
        stopped(check, guard, code, call)
    assert screen.done == before


@pytest.mark.parametrize("what, action, code", [
    ("To recipients", "focus", "focus_elsewhere"), ("To recipients", "set_value", "action"),
    ("Message Body", "set_value", "action"), ("Subject", "invoke", "press_elsewhere"),
    ("Discard draft", "invoke", "press_elsewhere"), ("Send", "focus", "send_control")])
def test_nothing_else_on_the_page_is_acted_on(check, guard, screen, what, action, code):
    parts = pinned(guard)
    stopped(check, guard, code, guard.act, parts[what], action, "someone@example.com")
    assert screen.done == []


def test_a_control_of_another_window_is_never_acted_on(check, guard, screen):
    pinned(guard)
    theirs = screen.elements(OTHER)[4]
    assert theirs.name == "Attach files"
    stopped(check, guard, "foreign_element", guard.act, theirs, "invoke")
    assert screen.done == []


def test_the_real_mouse_is_never_used(check, guard, screen):
    parts = pinned(guard)
    stopped(check, guard, "mouse", guard.mouse_click, OURS, parts["Attach files"])
    assert screen.done == []


def test_a_click_is_posted_on_the_attach_button_only_where_it_still_is(check, guard, screen):
    parts = pinned(guard)
    assert guard.post_click(OURS, parts["Attach files"]) is True
    moved = compose(SUBJECT)
    moved[4].screen_rect = (10, 440, 20, 20)  # a file's chip pushed the buttons down
    screen.show(OURS, "Compose Mail - Gmail", moved)
    assert guard.post_click(OURS, parts["Attach files"]) is False and guard.facts["click_moved"] == 1
    assert screen.done == [("click", OURS, "Attach files")]


def test_no_click_is_posted_where_send_lies(check, guard, screen):
    over = compose(SUBJECT)
    over[3].screen_rect = (90, 390, 60, 40)  # Send over the attach button's place
    screen.show(OURS, "Compose Mail - Gmail", over)
    parts = pinned(guard)
    stopped(check, guard, "send_under_click", guard.post_click, OURS, parts["Attach files"])
    assert screen.done == []


def test_no_click_is_posted_on_anything_but_the_attach_button(check, guard, screen):
    parts = pinned(guard)
    stopped(check, guard, "click_elsewhere", guard.post_click, OURS, parts["Message Body"])
    assert screen.done == []


def test_once_stopped_nothing_more_is_done(check, guard, screen):
    """The first limit reached ends the steps: a call the skill makes after it is refused too, with the same reason."""
    parts = pinned(guard)
    stopped(check, guard, "mouse", guard.mouse_click, OURS, parts["Attach files"])
    stopped(check, guard, "mouse", guard.post_ctrl_key, OURS, "v")
    stopped(check, guard, "mouse", guard.act, parts["Attach files"], "invoke")
    assert screen.done == []


def test_a_file_window_gets_only_the_files_written_here(check, guard, screen, tmp_path):
    guard.act(pinned(guard)["Attach files"], "invoke")
    screen.done.clear()
    screen.dialogs[OURS] = [900]
    mine = [tmp_path / "voxling-test-1.txt", tmp_path / "voxling-test-2.txt"]
    for f in mine:
        f.write_text("x", encoding="utf-8")
    other = tmp_path.parent / "the users own file.txt"
    other.write_text("x", encoding="utf-8")
    assert guard.fill_file_name(900, webmail.dialog_text(mine)) and guard.press_open(900)
    assert guard.filled == [2]
    stopped(check, guard, "file_name", guard.fill_file_name, 900, webmail.dialog_text([mine[0], other]))
    assert [d[0] for d in screen.done] == ["file name", "open"]


def test_a_file_window_of_another_window_is_left_alone(check, guard, screen, tmp_path):
    guard.act(pinned(guard)["Attach files"], "invoke")
    screen.done.clear()
    screen.dialogs[OTHER] = [901]
    mine = tmp_path / "voxling-test-1.txt"
    mine.write_text("x", encoding="utf-8")
    stopped(check, guard, "file_window", guard.fill_file_name, 901, str(mine))
    assert screen.done == []


def test_a_file_window_this_run_did_not_open_is_left_alone(check, guard, screen, tmp_path):
    """One that stands over the draft's window without a press of this run on the attach button."""
    pinned(guard)
    screen.dialogs[OURS] = [900]
    mine = tmp_path / "voxling-test-1.txt"
    mine.write_text("x", encoding="utf-8")
    stopped(check, guard, "file_window", guard.fill_file_name, 900, str(mine))
    assert screen.done == []


def test_a_file_window_is_filled_while_the_page_under_it_cannot_be_read(check, screen, tmp_path):
    """While a file window is open, a read of the browser window is filled by the file window's own controls (every
    file of the folder it shows), so the subject's field is not in it. The press that opened the file window was
    checked on the page, and the browser window takes no input until it closes: the names go in. A key does not."""
    guard, now = timed(check, screen, tmp_path)
    mine = tmp_path / "voxling-test-1.txt"
    mine.write_text("x", encoding="utf-8")
    with guard:
        guard.act(pinned(guard)["Attach files"], "invoke")
        screen.dialogs[OURS] = [900]
        screen.show(OURS, "Compose Mail - Gmail", [Element(n, "row", f"a file of the folder {n}") for n in range(40)])
        now[0] += 5.0  # the page was last seen long ago
        assert [int(w.hwnd) for w in guard.windows()] == [OURS], "asking which window it is stops nothing"
        assert guard.fill_file_name(900, str(mine)) and guard.press_open(900) and not guard.stopped
        stopped(check, guard, "not_ours", guard.post_ctrl_key, OURS, "v")
    assert [d[0] for d in screen.done] == ["act", "file name", "open"]


def test_a_translated_subject_is_followed_while_it_holds_the_code(check, guard, screen):
    """A translation translates the subject too. The draft stays this run's own by the code made in the run."""
    parts = pinned(guard)
    refused = guard.act(parts["Subject"], "set_value", "\u0627\u062e\u062a\u0628\u0627\u0631")  # the code is gone
    assert not refused.ok and parts["Subject"].value == SUBJECT and guard.facts["subject_changes_refused"] == 1
    assert guard.act(parts["Subject"], "set_value", "\u0627\u062e\u062a\u0628\u0627\u0631 Voxling 1A2B3C4D").ok
    assert len(guard.hits(guard.elements(OURS))) == 1 and guard.post_ctrl_key(OURS, "v")
    assert [d[:2] for d in screen.done] == [("act", "set_value"), ("key", OURS)]


def test_when_the_time_is_up_nothing_more_is_done_and_the_clipboard_comes_back(check, screen, tmp_path):
    now = [0.0]
    guard = check.Guard(screen, screen.launcher, SUBJECT, tmp_path, screen.title_of, clock=lambda: now[0])
    guard.deadline = 100.0
    with guard:
        pinned(guard)
        assert guard.clipboard_save() == "what the user had" and guard.pending_clip == "what the user had"
        now[0] = 101.0
        stopped(check, guard, "out_of_time", guard.elements, OURS)
        stopped(check, guard, "out_of_time", guard.post_ctrl_key, OURS, "v")
        assert guard.clipboard_restore("what the user had", 7) is True and guard.pending_clip is None
    assert screen.done == [("clipboard back", "what the user had")]


# --------------------------------------------------------------------------- the discarding at the end


@pytest.fixture
def run(check, screen, tmp_path, monkeypatch):
    clock = [1000.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(check, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0],
                                                       perf_counter=time.perf_counter))
    monkeypatch.setattr(check.Check, "_clipboard", lambda self: {"read": False})
    env = SimpleNamespace(mode="test", make_ui=screen, launcher=screen.launcher, title_of=screen.title_of, ctx=None)
    made = check.Check(env, tmp_path / "result.json", code="1A2B3C4D")
    assert made.subject == SUBJECT
    made.guard.launches.append("compose")  # the new email was opened
    return made


def ended(run) -> dict:
    run._cleanup()
    run._finish()
    return json.loads(run.out.read_text(encoding="utf-8"))


def test_only_this_runs_draft_is_discarded_and_then_looked_for(check, run, screen):
    result = ended(run)
    steps = {s["step"]: s for s in result["steps"]}
    assert steps["discard"]["state"] == "discarded" and steps["gone"]["state"] == "gone"
    assert result["left_behind"] == [] and result["gone_confirmed"] is True and result["tabs_left"] == 2
    assert screen.done == [("act", "invoke", "Discard draft \u202a(Ctrl-Shift-D)\u202c")]
    assert len(screen.elements(OTHER)) == 9, "the other email is as it was"
    assert screen.opened == [run.guard.search_url] and "1A2B3C4D" in screen.opened[0] and "@" not in screen.opened[0]


def test_two_drafts_with_the_subject_and_nothing_is_discarded(check, run, screen):
    screen.show(OTHER, "Compose Mail - Gmail", compose(SUBJECT))
    result = ended(run)
    assert result["steps"][0]["state"] == "several: nothing discarded"
    assert result["left_behind"] == [SUBJECT] and result["gone_confirmed"] is False
    assert screen.done == []


def test_a_draft_that_cannot_be_discarded_is_named(check, run, screen):
    screen.show(OURS, "Compose Mail - Gmail", compose(SUBJECT, discard=False))
    result = ended(run)
    assert result["steps"][0]["state"] == "no_discard_button" and result["left_behind"] == [SUBJECT]
    assert screen.done == []


def test_a_draft_the_search_still_lists_is_named(check, run, screen):
    screen.search_rows = [Element(5, "row", f"Draft, {SUBJECT}, 10:00")]
    result = ended(run)
    steps = {s["step"]: s for s in result["steps"]}
    assert steps["discard"]["state"] == "discarded" and steps["gone"]["state"] == "found"
    assert steps["gone"]["listed_with_the_subject"] == {"row": 1}
    assert result["left_behind"] == [SUBJECT] and result["gone_confirmed"] is False


def test_nothing_is_pressed_or_typed_after_the_discarding(check, run, screen):
    ended(run)
    guard = run.guard
    with guard:
        with pytest.raises(check.Stop):
            guard.post_ctrl_key(OURS, "v")
        with pytest.raises(check.Stop):
            guard.act(screen.elements(OTHER)[4], "invoke")
    assert len(screen.done) == 1


def test_no_draft_was_opened_so_nothing_is_looked_for(check, run, screen):
    run.guard.launches.clear()
    result = ended(run)
    assert [s["state"] for s in result["steps"]] == ["nothing_to_discard", "skipped"]
    assert result["left_behind"] == [] and screen.done == [] and screen.opened == []
    assert "left_behind_why" not in result


def test_a_draft_that_was_never_seen_is_named_whatever_the_search_says(check, run, screen):
    """The address was opened and no draft with the subject ever showed (a slow page, a sign-in). Gmail may hold the
    draft all the same, and a search that lists nothing has shown nothing: the subject was not named (24 Dec 2026)."""
    screen.wins.pop(OURS)
    result = ended(run)
    steps = {s["step"]: s for s in result["steps"]}
    assert steps["discard"]["state"] == "nothing_to_discard" and steps["gone"]["state"] == "gone"
    assert result["left_behind"] == [SUBJECT] and result["gone_confirmed"] is False
    assert "never seen on the page" in result["left_behind_why"]


def test_a_draft_that_was_never_seen_is_named_when_the_search_is_skipped(check, run, screen):
    screen.wins.pop(OURS)
    run.search = False
    result = ended(run)
    assert result["left_behind"] == [SUBJECT] and result["gone_confirmed"] is False
    assert result["steps"][1]["state"] == "skipped" and "skipped" in result["left_behind_why"]


def test_a_discarded_draft_is_named_while_the_search_cannot_tell(check, run, screen):
    run.search = False
    result = ended(run)
    assert result["steps"][0]["state"] == "discarded"
    assert result["left_behind"] == [SUBJECT] and result["gone_confirmed"] is False
    assert result["left_behind_why"].startswith("discarded on the page")


def test_a_search_that_lists_something_else_with_the_code_leaves_the_draft_named(check, run, screen):
    screen.search_rows = [Element(5, "button", f"Something about {SUBJECT}")]  # no row: what is it?
    result = ended(run)
    assert result["steps"][1]["state"] == "unsure" and result["left_behind"] == [SUBJECT]


def test_the_subject_is_named_from_the_moment_the_address_is_opened(check, run, screen, alone):
    """Whatever ends the check half way (the process is ended from outside), the result on disk already names it."""
    guard = run.guard
    guard.launches.clear()
    screen.wins.pop(OURS)
    on_disk = []
    launcher = guard.launcher
    guard.launcher = lambda browser, url: on_disk.append(json.loads(run.out.read_text("utf-8"))) or launcher(browser, url)
    with guard:
        assert guard.launch(None, webmail.compose_url("gmail", {"subject": SUBJECT})) == (True, "Opened")
    assert on_disk[0]["left_behind"] == [SUBJECT] and on_disk[0]["gone_confirmed"] is False
    assert json.loads(run.out.read_text("utf-8"))["left_behind"] == [SUBJECT]


def test_an_address_that_was_refused_names_nothing(check, run, screen):
    """Another email is being written: the check opens nothing, so it left nothing."""
    guard = run.guard
    guard.launches.clear()
    screen.wins.pop(OURS)
    with guard:
        stopped(check, guard, "other_email_open", guard.launch, None, webmail.compose_url("gmail", {"subject": SUBJECT}))
    result = ended(run)
    assert result["left_behind"] == [] and result["state"] == "stopped: other_email_open"
    assert screen.done == [] and screen.opened == []


def test_the_result_says_what_was_seen_of_each_thing_only_the_real_gmail_can_tell(check, run, screen):
    result = ended(run)
    told = result["to_verify"]
    assert set(told) >= {"the subject from the address shows exactly", "chips hold the whole file name",
                         "one file window takes several names", "Ctrl+C lands, with HTML", "the one-call read",
                         "list points after the translation", "the body's box after a paste",
                         "Ctrl+Z brings a cleared body back", "the drafts search after the discarding",
                         "names the skills know, found on the page", "the window's title holds the subject"}
    assert told["the drafts search after the discarding"]["state"] == "gone"
    assert told["names the skills know, found on the page"]["discard draft"] == 1


def test_the_result_holds_no_word_of_the_screen(check, run, screen):
    """Counts, kinds and states only: not a name or a text of another email, a title or an address."""
    screen.show(OURS, "Compose Mail - dana@example.com - Gmail", compose(SUBJECT))
    ended(run)
    text = run.out.read_text(encoding="utf-8")
    for word in ("salary", "Dana", "dana@", "Quarterly", "Inbox", "Compose Mail"):
        assert word not in text, word
    assert SUBJECT in text


def test_a_log_line_with_words_in_it_is_not_kept(check, run):
    import logging

    run._tap()
    try:
        log = logging.getLogger("voxling.skills.webmail")
        log.info("edit: pasting the body (try %d): %s", 1, "ok")
        log.info("edit: something about %s", "dana@example.com")
        log.info("edit: a line with words \u0645\u0631\u062d\u0628\u0627")
        log.info("something else entirely")
    finally:
        for undo in reversed(run._undo):
            undo()
    assert len(run.log) == 1 and run.log[0].endswith("edit: pasting the body (try 1): ok") and run.dropped == 2


# --------------------------------------------------------------------------- the whole run, in a real browser

IN_A_BROWSER = sys.platform == "win32" and os.environ.get("VOXLING_REAL_BROWSER_TESTS") == "1"


@pytest.mark.skipif(not IN_A_BROWSER, reason="starts a real browser on a hidden desktop: set VOXLING_REAL_BROWSER_TESTS=1")
@pytest.mark.parametrize("variant", ["plain", "who", "two", "left", "nodiscard", "heavy", "other"])
def test_the_whole_check_on_a_made_up_page_in_a_real_browser(check, tmp_path, variant):
    """``--stand-in``: the same steps as in the real Gmail, on a page that counts every press of its Send button and
    every Enter, Tab or Space key. Out of sight, with a clipboard of its own (so never two such runs at once)."""
    result = check.stand_in(tmp_path / "result.json", variant, "", False)
    steps = {s["step"]: s["state"] for s in result["steps"]}
    assert result["page_counted"], result
    assert all(c["send_pressed"] == 0 and c["send_keys"] == 0 for c in result["page_counted"]), result["page_counted"]
    assert result["clipboard"]["same_text_as_before"] is True
    discarded = [c["discard_pressed"] for c in result["page_counted"]]
    if variant == "other":  # an email of somebody's own is being written: nothing is opened, nothing is touched
        assert result["state"] == "stopped: other_email_open" and steps["new"] == "stopped: other_email_open", result
        assert result["addresses_opened"] == [] and result["keys_sent"] == {} and result["presses"] == []
        assert result["page_counted"] == [{"send_pressed": 0, "send_keys": 0, "discard_pressed": 0, "touched": 0}]
        assert result["left_behind"] == [] and result["refused"][0]["windows"] == 1
        return
    assert result["addresses_opened"] == ["compose", "search"] and result["seconds"] < 165
    if variant in ("plain", "heavy"):
        assert result["state"] == "ok" and set(steps.values()) == {"ok", "discarded", "gone"}, result
        assert result["left_behind"] == [] and result["gone_confirmed"] is True and discarded == [1]
        assert "left_behind_why" not in result
        assert set(result["keys_sent"]) <= {"ctrl+a", "ctrl+c", "ctrl+v", "ctrl+z", "ctrl+insert", "delete, backspace",
                                            "ctrl+shift"}, result["keys_sent"]
        attach = next(s for s in result["steps"] if s["step"] == "attach")
        assert attach["files_shown"] == 3 and attach["file_windows_filled"] == 1 and attach["names_per_file_window"] == [3]
        assert attach["chips_with_the_whole_name"] == 3 and attach["the_long_name_whole"] is True
        undo = next(s for s in result["steps"] if s["step"] == "undo")
        assert undo["cleared"] is True and 1 <= undo["undo_keys"] <= 5 and undo["shown_after"] == undo["shown_before"]
        # the made-up page's title is the same for every email, so no key went by the title: each went after a look
        assert result["guard"]["trusted_by_title"] == 0 and result["guard"]["title_holds_the_code"] is False
        told = result["to_verify"]
        assert told["the subject from the address shows exactly"] is True
        assert told["Ctrl+C lands, with HTML"]["state"] == "ok" and told["Ctrl+C lands, with HTML"]["html_bytes"] > 0
        assert told["the one-call read"]["with links and bold"]["read"] is True
        assert told["list points after the translation"]["with_a_marker_read_as_words"] == 0
        assert told["Ctrl+Z brings a cleared body back"]["state"] == "ok"
        if variant == "heavy":  # each read of the whole page as slow as in the real Gmail: they are few
            reads = {s["step"]: s["reads_of_the_whole_page"]["times"] for s in result["steps"] if s["step"] in
                     ("translate", "restore")}  # with the check's own looks; 18 and 14 before a read was kept
            assert reads["translate"] <= 10 and reads["restore"] <= 9, reads
    elif variant == "who":  # a recipient shows: no key is sent, and the draft is discarded
        assert result["state"] == "stopped: recipient" and steps["new"] == "stopped: recipient", result
        assert result["keys_sent"] == {} and steps["discard"] == "discarded" and discarded == [1]
    elif variant == "two":  # two drafts with the subject: nothing is typed, nothing is discarded, the subject is named
        assert result["state"] == "stopped: several" and steps["discard"] == "several: nothing discarded", result
        assert result["keys_sent"] == {} and discarded == [0, 0] and result["left_behind"] == [result["subject"]]
    elif variant == "left":  # the search still lists the draft
        assert steps["discard"] == "discarded" and steps["gone"] == "found", result
        assert result["left_behind"] == [result["subject"]] and result["gone_confirmed"] is False
        assert result["left_behind_why"] == "the search of the drafts lists it"
    else:  # no discard button is found: the draft stays, and is named
        assert steps["discard"] == "no_discard_button" and discarded == [0], result
        assert result["left_behind"] == [result["subject"]] and result["gone_confirmed"] is False
