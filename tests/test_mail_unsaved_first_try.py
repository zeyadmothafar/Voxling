"""Emailing a workbook, document or deck that is open and was never saved, in one run; and a fast attach in Gmail.

On 25 Dec 2026 a new workbook, never saved, was to be emailed with a summary. ``web.mail_with_files`` wrote the summary
(14.8 s) and only then found that the workbook needs a place to be saved in. The question came back as a failed step of a
failed job, and after the answer the summary was written a second time. In the second run the email stayed without its
text (its body was looked for once, too early), and three presses of Gmail's attach button (12 s) opened nothing before
the mouse did.

* The file is saved before anything is read or written: the question where to save, when there is one, comes at once, and
  as a question. The answer, and the same call again, end in a draft with the file attached.
* A summary written for an email that then could not be drafted is kept for the next try.
* A file still held for a moment after its save is waited for, within a bound.
* The draft's body is waited for. The press that opened the file window comes first the next time.

Office is the fake COM of ``test_skills_office``, the browser the ``FakeMail`` of ``test_browser_tasks`` and the text
model the one of ``test_skill_summaries``: nothing real is started, pressed or asked."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_attach_in_use import Asked, Lock, attach, ctx_for, presses, savable, settings, windows_only
from tests.test_browser_tasks import CHROME, FakeMail, deck, fast, launched, ok, pc  # noqa: F401
from tests.test_skill_summaries import model  # noqa: F401
from tests.test_skills_office import FakeCom
from voxling.skills import office, webmail, xlsx_text
from voxling.skills.base import load_all
from voxling.skills.runner import ASKING, DONE, FAILED, DraftTracker, SkillRunner

load_all()

MAIL = "web.mail_with_files"
ASK = "make a new file with my numbers"
EMAIL = "take this file, attach it to a new gmail email and put a summary of it in the email"


@dataclass
class Page(FakeMail):
    """A new Gmail email that takes its text, like the page of the practice stand-ins, but only once its body shows:
    ``body_after`` reads of the page come before that."""
    body_after: int = 0
    reads: int = 0

    def elements(self, hwnd):
        out = super().elements(hwnd)
        if hwnd != self.hwnd:
            return out
        self.reads += 1
        return [e for e in out if e.name != "Message Body" or self.reads > self.body_after]


@pytest.fixture
def world(monkeypatch, fast, launched, tmp_path, model):  # noqa: F811
    """A runner on fake Office apps, with a new Gmail email in Chrome that takes what it is given."""
    com = FakeCom()
    previous = office.use_com_layer(com)
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: False)
    page = Page(on_screen=True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: page)
    bodies: list[str] = []

    def write(ui, hwnd, text, rtl, kind=""):
        bodies.append(text)
        page.page_body = text
        return {"state": "ok", "how": "paste", "kept": []}

    monkeypatch.setattr(webmail, "write_new_body", write)
    # The fake Excel writes no real workbook: what the saved file holds is given here.
    monkeypatch.setattr(xlsx_text, "read", lambda path: {"sheets": ["Sheet1"], "text": f"story 1 of {Path(path).name}"})
    for name in ("Desktop", "Documents"):
        (tmp_path / name).mkdir(exist_ok=True)
    yield SimpleNamespace(com=com, page=page, bodies=bodies, model=model, home=tmp_path)
    office.use_com_layer(previous)


def runner(world, request: str = ASK, **kw) -> SkillRunner:
    r = SkillRunner(settings(**kw), home=world.home)
    r.drafts = DraftTracker(request)
    return r


def call(r: SkillRunner, name: str, args: dict) -> dict:
    return asyncio.run(r.call(name, args, mode="background"))


def make(world, r: SkillRunner, kind: str) -> str:
    """A new file of that kind, open and never saved; its name."""
    if kind == "excel":
        out = call(r, "office.excel_new", {"values": [["Month", "Assets"], ["Jan", 10]]})
        name = out["data"].get("workbook")
    elif kind == "word":
        out = call(r, "office.word_new", {"title": "Plan", "paragraphs": [{"text": "story 1 of the plan"}]})
        name = out["data"].get("document")
    else:
        out = call(r, "office.ppt_new", {"slides": [{"title": "Solar power", "bullets": ["story 1 of the deck"]}]})
        name = out["data"].get("presentation")
        savable(world.com)
    assert out["status"] == DONE and name, out
    return name


def email(name: str, **more) -> dict:
    return {"service": "gmail", "attachments": [name], "subject": "Deck", "summary": True, **more}


@pytest.fixture
def read_back(monkeypatch):
    """What the reading skills give: the fake apps save no real presentation or document."""
    from voxling.skills.base import REGISTRY, SkillResult

    def gives(**data):
        async def read(args, ctx):
            assert "path" not in args or Path(args["path"]).is_file()
            return SkillResult(True, "Read it.", data)

        return read

    monkeypatch.setattr(REGISTRY["office.ppt_read"], "do",
                        gives(slides=[{"number": 1, "title": "Solar power", "text": "story 1"}]))
    monkeypatch.setattr(REGISTRY["office.word_read"], "do", gives(blocks=[{"text": "story 1 of the plan"}]))


# =========================================================================== one run


@pytest.mark.parametrize("kind", ["excel", "word", "powerpoint"])
def test_an_open_file_never_saved_ends_in_a_draft_with_it_attached_in_one_run(world, read_back, kind):
    r = runner(world)
    name = make(world, r, kind)
    r.drafts = DraftTracker(EMAIL + ", save it on my desktop")
    out = call(r, MAIL, email(name))
    assert out["status"] == DONE and out["ok"], out["summary"]
    saved, = (world.home / "Desktop").iterdir()
    assert world.page.attached == [saved.name] and out["data"]["attachments"] == [str(saved)]
    assert len(world.model.requests) == 1 and len(world.bodies) == 1 and "story 1" in world.bodies[0]
    assert f"{name} had never been saved, so Voxling saved it to {saved}" in out["summary"]
    assert "not sent" in out["summary"].casefold()


@pytest.mark.parametrize("kind", ["excel", "word", "powerpoint"])
def test_where_to_save_is_asked_before_anything_is_written_and_the_answer_finishes_the_job(world, read_back, kind,
                                                                                         launched):  # noqa: F811
    """The user's words name no place and the setting says ask: one question at once, no summary before it, and the
    same call after the answer does the whole job."""
    r = runner(world, save_ask=True)
    name = make(world, r, kind)
    r.drafts = DraftTracker(EMAIL)
    out = call(r, MAIL, email(name))
    assert out["status"] == ASKING, "a question for the user, not a failed job"
    assert out["data"]["needs_place"] is True and "Where should I save it" in out["data"]["question"]
    assert not world.model.requests and not launched and not world.page.attached
    assert r.drafts.save.hear("Save it on my desktop.")
    out = call(r, MAIL, email(name))
    assert out["status"] == DONE and out["ok"], out["summary"]
    saved, = (world.home / "Desktop").iterdir()
    assert world.page.attached == [saved.name] and len(world.model.requests) == 1


def test_the_drafts_own_question_is_a_question_too(world, launched):  # noqa: F811
    """web.mail_draft called by itself with a file never saved: it asks, it does not fail."""
    r = runner(world, save_ask=True)
    name = make(world, r, "excel")
    r.drafts = DraftTracker(EMAIL)
    out = call(r, "web.mail_draft", {"service": "gmail", "subject": "Deck", "attachments": [name]})
    assert out["status"] == ASKING and out["data"]["needs_place"] is True and not launched


def test_a_place_the_user_chose_earlier_in_the_conversation_is_not_asked_for_again(world):
    r = runner(world, ASK + " and save it on my desktop", save_ask=True)
    first = make(world, r, "word")
    assert call(r, "office.word_save", {"document": first, "path": "Notes.docx"})["ok"]
    r.drafts = DraftTracker(ASK)
    name = make(world, r, "excel")
    r.drafts = DraftTracker(EMAIL)
    out = call(r, MAIL, email(name))
    assert out["status"] == DONE and out["ok"], out["summary"]
    assert (world.home / "Desktop" / world.page.attached[0]).is_file()


def test_words_against_saving_win_over_the_earlier_place(world):
    r = runner(world, ASK + " and save it on my desktop", save_ask=True)
    first = make(world, r, "word")
    assert call(r, "office.word_save", {"document": first, "path": "Notes.docx"})["ok"]
    name = make(world, r, "excel")
    r.drafts = DraftTracker(EMAIL + ", don't save it")
    assert call(r, MAIL, email(name))["status"] == ASKING and not world.page.attached


def test_the_folder_from_settings_is_no_place_the_user_chose(world):
    r = runner(world)  # save_ask off: the first file goes to the folder from Settings
    first = make(world, r, "word")
    assert call(r, "office.word_save", {"document": first, "path": "Notes.docx"})["ok"]
    r.settings.save_ask = True
    name = make(world, r, "excel")
    r.drafts = DraftTracker(EMAIL)
    assert call(r, MAIL, email(name))["status"] == ASKING


def test_an_older_file_with_the_open_workbooks_name_is_not_attached_in_its_place(world):
    """"Book1" is the open workbook. Book1.xlsx from another day is on the desktop."""
    r = runner(world)
    name = make(world, r, "excel")
    old = world.home / "Desktop" / f"{name}.xlsx"
    old.write_text("another day")
    r.drafts = DraftTracker(EMAIL + ", save it on my desktop")
    out = call(r, MAIL, email(name))
    assert out["ok"], out["summary"]
    assert world.page.attached == [f"{name} (2).xlsx"] and old.read_text() == "another day"


def test_a_file_given_with_its_folder_is_that_file_whatever_was_saved_before(world):
    r = runner(world)
    name = make(world, r, "excel")
    r.drafts = DraftTracker(EMAIL + ", save it on my desktop")
    assert call(r, MAIL, email(name))["ok"]
    other = world.home / "Documents" / f"{name}.xlsx"  # another file of that name
    other.write_text("the other one")
    out = call(r, MAIL, email(str(other), summary=False))
    assert out["data"]["attachments"] == [str(other)]


# =========================================================================== nothing written twice


def test_a_draft_that_fails_keeps_the_saved_file_and_the_summary_for_the_next_try(world, monkeypatch):
    from voxling.skills import browsers

    works = browsers.launch
    r = runner(world)
    name = make(world, r, "excel")
    r.drafts = DraftTracker(EMAIL + ", save it on my desktop")
    monkeypatch.setattr(browsers, "launch", lambda *a, **k: (False, "no browser"))
    out = call(r, MAIL, email(name))
    assert out["status"] == FAILED and out["data"]["failed_step"] == "web.mail_draft" and not world.bodies
    monkeypatch.setattr(browsers, "launch", works)
    out = call(r, MAIL, email(name))  # the same call again, by the name it had when it was not saved
    assert out["ok"], out["summary"]
    assert len(world.model.requests) == 1, "the summary is written once"
    assert "What story 1 says, in short." in world.bodies[0] and "One point of story 1." in world.bodies[0]
    saved, = (world.home / "Desktop").iterdir()
    assert world.page.attached == [saved.name], "saved once"
    # In the email now: a new request for one gets new words.
    r.drafts = DraftTracker("write me another gmail email with this file and a summary")
    call(r, MAIL, email(str(saved)))
    assert len(world.model.requests) == 2


# =========================================================================== a file still held after its save


@windows_only
def test_a_file_locked_for_a_moment_is_waited_for(tmp_path, monkeypatch):
    path = tmp_path / "Book1.xlsx"
    path.write_bytes(b"PK")
    lock = Lock(path).__enter__()

    async def go():
        async def free():
            await asyncio.sleep(0.4)
            lock.__exit__()

        freeing = asyncio.create_task(free())
        state = await office.wait_for_file(path, 5.0)
        assert freeing.done(), "it was read only after the lock was gone"
        return state

    assert asyncio.run(go()) == ""


@windows_only
def test_the_wait_for_a_locked_file_ends(tmp_path):
    import time

    path = tmp_path / "Book1.xlsx"
    path.write_bytes(b"PK")
    with Lock(path):
        began = time.monotonic()
        assert asyncio.run(office.wait_for_file(path, 0.4)) == "locked"
        assert 0.3 < time.monotonic() - began < 3.0
    assert asyncio.run(office.wait_for_file(tmp_path / "none.xlsx", 0.2)) == "missing"
    assert office.READY_WAIT_S <= 10


def test_the_draft_starts_only_when_the_saved_file_can_be_read(world, monkeypatch):
    order: list[str] = []
    async def waited(path, seconds=None):
        order.append(f"waited for {Path(path).name}")
        return ""

    monkeypatch.setattr(office, "wait_for_file", waited)
    r = runner(world)
    name = make(world, r, "excel")
    monkeypatch.setattr(webmail, "attach_files", lambda *a, _real=webmail.attach_files, **k:
                        order.append("attached") or _real(*a, **k))
    assert call(r, MAIL, email(name))["ok"]
    assert order == [f"waited for {name}.xlsx", "attached"]
    other = make(world, r, "excel")  # web.mail_draft by itself waits too
    order.clear()
    call(r, "web.mail_draft", {"service": "gmail", "subject": "Deck", "attachments": [other]})
    assert order[:1] == [f"waited for {other}.xlsx"]


# =========================================================================== the body, once it shows


def test_the_body_is_written_once_it_shows(monkeypatch, fast, launched, deck, tmp_path):  # noqa: F811
    """25 Dec: "pasting the body (try 1): no_body", and the draft stayed without its text. Gmail shows its attach
    button before the body."""
    pc(monkeypatch, installed=(CHROME,))
    page = Page(on_screen=True, body_after=9)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: page)
    there: list[bool] = []

    def write(ui, hwnd, text, rtl, kind=""):
        there.append(webmail._body(ui, hwnd) is not None)
        page.page_body = text
        return {"state": "ok", "how": "paste", "kept": []}

    monkeypatch.setattr(webmail, "write_new_body", write)
    from tests.test_attach_in_use import run

    result = run("web.mail_draft", {"service": "gmail", "subject": "Deck", "body": "## Plan\n\n- One\n- Two",
                                    "attachments": [str(deck)]}, ctx_for(tmp_path))
    assert there == [True] and result.ok


def test_a_body_that_goes_away_for_a_moment_is_written_all_the_same(monkeypatch, fast):  # noqa: F811
    states = iter(["no_body", "ok"])
    tries: list[bool] = []

    def put(ui, hwnd, clip, body, before, *, start=False, old_html=""):
        tries.append(start)
        return {"state": next(states), "how": "paste", "body": ""}

    class Clip:
        def __init__(self, ui): ...
        def __enter__(self): return self
        def __exit__(self, *_): return None

    monkeypatch.setattr(webmail, "put_body", put)
    monkeypatch.setattr(webmail, "_Clip", Clip)
    monkeypatch.setattr(webmail, "shown", lambda ui, hwnd, target=None: webmail.Shown([], True))
    assert webmail.write_new_body(FakeMail(), 100, "Hello", False)["state"] == "ok" and tries == [True, True]


# =========================================================================== the attach button


def press_on(page, ready, mouse=lambda: "", first_rect=None):
    def button():
        found = webmail.attach_controls(page.elements(page.hwnd), "gmail")
        return found[0] if found else None

    return webmail.press(page, page.hwnd, button(), lambda: page.file_dialogs(page.hwnd), "attach button", button,
                         mouse, ("chrome", "gmail"), ready=ready)


def test_gmails_file_window_is_open_within_a_few_seconds_on_a_page_that_is_ready(fast):  # noqa: F811
    """The real page of 25 Dec: only the mouse opened it, after 12 s of other presses. The body was in by then."""
    page = FakeMail(on_screen=True, opens_with=("mouse_click",))
    at = fast[0]
    assert press_on(page, ready=True) == [page.dialog_hwnd]
    assert presses(page) == ["post_click", "invoke", "mouse_click"] and fast[0] - at <= 4.5
    again = FakeMail(on_screen=True, opens_with=("mouse_click",))
    at = fast[0]
    assert press_on(again, ready=True)
    assert presses(again) == ["mouse_click"] and fast[0] - at <= 0.5, "the way that worked comes first"


def test_what_the_real_gmail_answered_on_24_dec_opens_at_once(fast):  # noqa: F811
    page = FakeMail(on_screen=True, opens_with=("post_click", "mouse_click"))
    at = fast[0]
    assert press_on(page, ready=False)
    assert presses(page) == ["post_click"] and fast[0] - at <= 0.5


def test_a_page_that_may_still_load_keeps_its_time(fast):  # noqa: F811
    """Scripts that come 9 s late: the presses before the mouse still reach that far."""
    class Late(FakeMail):
        def _press(self, how):
            self.presses += 1
            self.dialog_open = how == "post_click" and fast[0] >= 9.0

    page = Late(on_screen=True)
    assert press_on(page, ready=False, mouse=lambda: pytest.fail("the mouse was asked for"))
    assert presses(page) == ["post_click", "invoke", "invoke", "post_click"]


def test_a_draft_with_its_body_in_uses_the_short_waits(world, monkeypatch):
    seen: list[bool] = []
    real = webmail.press
    monkeypatch.setattr(webmail, "press", lambda *a, **k: seen.append(k.get("ready", a[8] if len(a) > 8 else None))
                        or real(*a, **k))
    r = runner(world)
    assert call(r, MAIL, email(make(world, r, "excel")))["ok"] and seen == [True]


def test_no_click_is_sent_to_a_button_that_moved(fast):  # noqa: F811
    """Send stands beside the attach button: a click goes only where the button was seen a moment ago."""
    page = FakeMail(on_screen=True, opens_with=("invoke",))
    page.is_current = lambda element: False
    assert press_on(page, ready=True) and presses(page) == ["invoke"]


def test_the_click_goes_to_where_the_button_is_now(fast):  # noqa: F811
    class Moves(FakeMail):
        clicked = None

        def elements(self, hwnd):
            from dataclasses import replace

            self.moved = getattr(self, "moved", 0) + 1
            return [replace(e, screen_rect=(480, 600 + self.moved, 24, 24)) if e.name == "Attach files" else e
                    for e in super().elements(hwnd)]

        def post_click(self, hwnd, element):
            self.clicked = element.screen_rect[1], 600 + self.moved
            return super().post_click(hwnd, element)

    page = Moves()
    assert press_on(page, ready=True)
    assert page.clicked[0] == page.clicked[1]


def test_a_button_that_is_cut_off_is_brought_into_view_first(fast, caplog):  # noqa: F811
    """25 Dec: 25x7 pixels of the attach button showed (25x26 the day before), and the posted click opened nothing."""
    class CutOff(FakeMail):
        scrolled = False

        def elements(self, hwnd):
            from dataclasses import replace

            rect = (480, 640, 25, 26 if self.scrolled else 7)
            return [replace(e, screen_rect=rect) if e.name == "Attach files" else e for e in super().elements(hwnd)]

        def act(self, element, action, text=""):
            if action == "scroll":
                self.scrolled = True
                return ok()
            return super().act(element, action, text)

        def _press(self, how):
            if self.scrolled:
                super()._press(how)

    page = CutOff()
    with caplog.at_level("INFO", logger="voxling.skills.webmail"):
        assert press_on(page, ready=True)
    assert presses(page) == ["post_click"] and "only 25x7 of the button showed" in caplog.text
    assert "after bringing it into view: 25x26" in caplog.text


def test_no_to_the_mouse_still_leaves_the_way_without_it(monkeypatch, fast, deck, tmp_path):  # noqa: F811
    """The mouse opened it before, so it comes first; the user says no this time: the other presses are tried."""
    webmail._PRESS_WORKED[("chrome", "gmail", "attach button")] = "mouse_click"
    page = FakeMail(on_screen=True, opens_with=("post_click",))
    from voxling.brain.executor import SESSION

    monkeypatch.setattr(SESSION, "mouse_ok", False)
    assert attach(monkeypatch, tmp_path, deck, page, Asked(False)).ok and presses(page) == ["post_click"]
