"""Attaching a file that is still open in PowerPoint, Word or Excel, and the speed of "make a deck and email it".

On 19 Dec (voxling.log 17:49-17:50) a deck office.ppt_new had just made (open in PowerPoint, never saved) took
files.find 10 s to find nothing; once saved, the attach button took about 16 s (Invoke, Invoke again, a posted
click, then the real click that worked) and then Windows said the file was in use and nothing was attached.

* A file open in Office is attached as a copy with the same name (SaveCopyAs, or a plain copy for Word), from
  Voxling's own attach folder; only when no copy can be made is the document saved and closed, once, and said.
* The file window's "in use" message is closed with the window, and a copy of the file is attached instead.
* A press that opened the file window after Invoke did not is tried first next time (same browser and site).
* files.find looks at the files Voxling made in this conversation first; a repeat of the same call searches the disk.

Office is the fake COM of ``test_skills_office``; the browser is the fake of ``test_browser_tasks``. Nothing starts
a browser, moves the mouse, opens a dialog or touches the user's Office or files. A file is locked for real (no
sharing at all) where a test needs Windows to refuse reading it."""
from __future__ import annotations

import asyncio
import ctypes
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_browser_tasks import BRAVE, CHROME, FakeMail, deck, fast, launched, pc, window  # noqa: F401
from tests.test_skills_office import Collection, FakeCom, FakeComError, FakeOutlook
from voxling.skills import office, webmail
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import CATALOGUE_BUDGET, DONE, DraftTracker, SkillRunner, catalogue

load_all()

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="a Windows file lock")


def settings(**kw) -> SimpleNamespace:
    return SimpleNamespace(**{"web_browser": "", "drive_fallback": "session", "drive_allowed": False,
                              "allow_all": "off", "save_ask": False, "save_folder": "", "confirmations": True,
                              **kw})


class Asked:
    def __init__(self, answer: bool = True) -> None:
        self.answer = answer
        self.requests: list[dict] = []

    async def confirm(self, request: dict) -> bool:
        self.requests.append(request)
        return self.answer


def ctx_for(tmp_path, events=None, **kw) -> SkillContext:
    (tmp_path / "Documents").mkdir(exist_ok=True)
    return SkillContext(settings=settings(**kw), home=tmp_path, events=events)


def run(name: str, args: dict, ctx: SkillContext):
    """Like the skill runner: prepare, then run."""
    skill = REGISTRY[name]

    async def go():
        prepared = await skill.prepare_fn(dict(args), ctx) if skill.prepare_fn else dict(args)
        if not isinstance(prepared, dict):
            return prepared
        return await skill.run(prepared, ctx)

    return asyncio.run(go())


@pytest.fixture(autouse=True)
def no_session_mouse(monkeypatch):
    from voxling.brain.executor import SESSION

    monkeypatch.setattr(SESSION, "mouse_ok", False)
    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: False, raising=False)
    return SESSION


def use(com: FakeCom):
    previous = office.use_com_layer(com)
    return previous


@pytest.fixture
def layer():
    """Install a fake COM layer: ``layer(powerpoint=app, ...)``."""
    previous: list = []

    def install(**running):
        com = FakeCom(**running)
        previous.append(office.use_com_layer(com))
        return com

    yield install
    if previous:
        office.use_com_layer(previous[0])


class OpenDoc:
    """A document open in Office. ``content`` is what the app holds now (edits not saved yet included)."""

    def __init__(self, path: Path, content: bytes = b"PK\x03\x04edits not saved", saved: bool = True,
                 copies: bool = True) -> None:
        self.FullName, self.Name, self.Path = str(path), path.name, str(path.parent)
        self.Saved, self.content, self.can_copy = saved, content, copies
        self.copies: list[tuple[str, object]] = []
        self.closes: list[tuple] = []
        self.saves = 0

    def SaveCopyAs(self, path: str, file_format: object = None) -> None:
        if not self.can_copy:
            raise FakeComError(0x80004005, "no")
        Path(path).write_bytes(self.content)
        self.copies.append((path, file_format))

    def Save(self) -> None:
        self.saves += 1

    def Close(self, *args) -> None:
        self.closes.append(args)


class OpenWordDoc(OpenDoc):
    SaveCopyAs = None  # Word's object model has no SaveCopyAs


def app_with(collection: str, *docs: OpenDoc) -> SimpleNamespace:
    return SimpleNamespace(**{collection: Collection(list(docs))})


class Lock:
    """Hold ``path`` open with no sharing at all, the way a program that keeps a file locked does."""

    def __init__(self, path: Path) -> None:
        from ctypes import wintypes as W

        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateFileW.restype = W.HANDLE
        self.k.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
        self.k.CloseHandle.argtypes = [W.HANDLE]
        self.handle = self.k.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
        assert self.handle not in (None, W.HANDLE(-1).value), "could not lock the test file"

    def __enter__(self) -> "Lock":
        return self

    def __exit__(self, *_exc) -> None:
        self.k.CloseHandle(self.handle)


def attach(monkeypatch, tmp_path, path, fake, events=None, **kw):
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    return run("web.mail_attach", {"attachments": [str(path)]}, ctx_for(tmp_path, events, **kw))


def in_attach_folder(p: str | Path) -> bool:
    return Path(p).parent.parent == office.attach_dir()


# =========================================================================== a file open in Office


def test_a_deck_open_in_powerpoint_goes_to_gmail_as_a_copy_with_its_own_name(monkeypatch, fast, deck, tmp_path,
                                                                            layer):
    doc = OpenDoc(deck)
    layer(powerpoint=app_with("Presentations", doc))
    fake = FakeMail()
    result = attach(monkeypatch, tmp_path, deck, fake)
    assert result.ok and result.verified is True and fake.attached == [deck.name]
    sent = Path(fake.typed)
    assert in_attach_folder(sent) and sent.name == deck.name
    assert sent.read_bytes() == b"PK\x03\x04edits not saved"  # what PowerPoint holds, unsaved edits too
    assert doc.copies == [(str(sent), 24)] and not doc.closes and deck.read_bytes() == b"PK\x03\x04deck"
    assert "attached a copy" in result.summary and "left as it is" in result.summary


@windows_only
def test_a_locked_file_is_copied_by_save_copy_as(monkeypatch, fast, deck, tmp_path, layer):
    doc = OpenDoc(deck)
    layer(powerpoint=app_with("Presentations", doc))
    fake = FakeMail()
    with Lock(deck):
        with pytest.raises(OSError):
            shutil.copy2(deck, tmp_path / "plain copy.pptx")  # nothing else could read it
        result = attach(monkeypatch, tmp_path, deck, fake)
    assert result.ok and fake.attached == [deck.name]
    assert len(doc.copies) == 1 and in_attach_folder(doc.copies[0][0]) and not doc.closes


def test_a_workbook_open_in_excel_goes_in_as_a_copy(monkeypatch, fast, tmp_path, layer):
    book = tmp_path / "Budget.xlsx"
    book.write_bytes(b"PK\x03\x04book")
    doc = OpenDoc(book, b"PK\x03\x04book now")
    layer(excel=app_with("Workbooks", doc))
    fake = FakeMail()
    result = attach(monkeypatch, tmp_path, book, fake)
    assert result.ok and fake.attached == ["Budget.xlsx"] and Path(fake.typed).read_bytes() == b"PK\x03\x04book now"
    assert doc.copies[0][1] is None  # Excel's SaveCopyAs keeps the workbook's own format


def test_a_word_document_goes_in_as_a_plain_copy_and_unsaved_edits_are_said(monkeypatch, fast, tmp_path, layer):
    report = tmp_path / "Report.docx"
    report.write_bytes(b"PK\x03\x04on disk")
    doc = OpenWordDoc(report, saved=False)
    layer(word=app_with("Documents", doc))
    fake = FakeMail()
    result = attach(monkeypatch, tmp_path, report, fake)
    assert result.ok and fake.attached == ["Report.docx"]
    assert in_attach_folder(fake.typed) and Path(fake.typed).read_bytes() == b"PK\x03\x04on disk"
    assert "version last saved" in result.summary and not doc.closes


@windows_only
def test_a_locked_document_that_cannot_be_copied_is_saved_and_closed_once(monkeypatch, fast, tmp_path, layer):
    report = tmp_path / "Report.docx"
    report.write_bytes(b"PK\x03\x04on disk")
    doc = OpenWordDoc(report)
    layer(word=app_with("Documents", doc))
    fake = FakeMail()
    with Lock(report):
        result = attach(monkeypatch, tmp_path, report, fake)
    assert result.ok and doc.closes == [(-1,)]  # wdSaveChanges, once
    assert Path(fake.typed) == report.resolve()
    assert "closed it this once" in result.summary


def test_when_the_copy_is_not_attached_the_users_own_file_is_the_one_to_show(monkeypatch, fast, deck, tmp_path,
                                                                            layer):
    layer(powerpoint=app_with("Presentations", OpenDoc(deck)))
    fake = FakeMail(chip_shows=False)
    result = attach(monkeypatch, tmp_path, deck, fake)
    assert not result.ok and result.data["reason"] == "not_seen"
    assert result.data["reveal"] == str(deck.resolve()) and "attached a copy" in result.summary


def test_a_file_that_is_not_open_is_attached_as_it_is(monkeypatch, fast, deck, tmp_path, layer):
    other = OpenDoc(tmp_path / "Other.pptx")
    layer(powerpoint=app_with("Presentations", other))
    fake = FakeMail()
    result = attach(monkeypatch, tmp_path, deck, fake)
    assert result.ok and Path(fake.typed) == deck.resolve() and not other.copies
    assert "copy" not in result.summary


def test_only_office_files_are_looked_for_in_office(monkeypatch, fast, tmp_path, layer):
    com = layer()
    note = tmp_path / "notes.txt"
    note.write_text("x")
    fake = FakeMail()
    result = attach(monkeypatch, tmp_path, note, fake)
    assert result.ok and com.calls == 0


# =========================================================================== the "file in use" message


@dataclass
class InUseMail(FakeMail):
    """The file window shows "the file is in use" on top of itself for a locked file, instead of taking it."""
    locked: tuple = ()
    popup: bool = False
    opened_files: list = field(default_factory=list)

    def press_open(self, dialog):
        self.opened_files.append(self.typed)
        if Path(self.typed).resolve() in {Path(p).resolve() for p in self.locked}:
            self.acted.append(("Open", "invoke"))
            self.popup = True
            return True
        return super().press_open(dialog)

    def popups(self, dialog):
        return [300] if self.popup and self.dialog_open and dialog == self.dialog_hwnd else []

    def cancel_dialog(self, dialog):
        self.popup = False
        super().cancel_dialog(dialog)


def test_the_in_use_message_is_closed_and_a_copy_is_attached(monkeypatch, fast, deck, tmp_path, caplog):
    fake = InUseMail(locked=(deck,))
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    result = attach(monkeypatch, tmp_path, deck, fake)
    assert result.ok and result.verified is True and fake.attached == [deck.name]
    first, second = fake.opened_files
    assert Path(first) == deck.resolve() and in_attach_folder(second) and Path(second).name == deck.name
    assert fake.cancelled == 1 and not fake.popup and not fake.dialog_open
    assert "in use by another program" in result.summary
    assert "showed a message instead of taking the file" in caplog.text
    assert "trying again with a copy" in caplog.text


@windows_only
def test_a_file_in_use_that_cannot_be_copied_says_why_and_what_to_do(monkeypatch, fast, deck, tmp_path, caplog):
    fake = InUseMail(locked=(deck,))
    caplog.set_level("INFO")
    with Lock(deck):
        result = attach(monkeypatch, tmp_path, deck, fake)
    assert not result.ok and result.data["reason"] == "file_in_use" and fake.attached == []
    assert result.data["reveal"] == str(deck.resolve()) and not fake.dialog_open
    assert "in use by another program" in result.error and "Close it" in result.error
    assert "NOT attached" in result.summary and "close it in that program" in result.summary
    assert "reason=file_in_use" in caplog.text


@windows_only
def test_a_draft_in_gmail_says_the_email_is_open_when_the_file_stays_in_use(monkeypatch, fast, launched, deck,
                                                                           tmp_path):
    pc(monkeypatch, installed=(CHROME,))
    fake = InUseMail(locked=(deck,))
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    with Lock(deck):
        result = run("web.mail_draft", {"service": "gmail", "subject": "Deck", "attachments": [str(deck)]},
                     ctx_for(tmp_path))
    assert not result.ok and result.data["reason"] == "file_in_use" and result.data["draft_open"] is True
    assert "Opened a new Gmail email" in result.summary and "not sent" in result.summary


# =========================================================================== the press that worked last time


def presses(fake) -> list[str]:
    return [how for name, how in fake.acted if name in ("Attach files", "Attach file")]


def test_a_press_that_worked_after_invoke_did_not_comes_first_next_time(monkeypatch, fast, deck, tmp_path, caplog):
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    outlook = {"service": "outlook", "title": "Mail - Outlook - Google Chrome"}
    first = FakeMail(on_screen=True, opens_with=("post_click", "mouse_click"), **outlook)
    assert attach(monkeypatch, tmp_path, deck, first).ok
    assert presses(first) == ["invoke", "invoke", "post_click"]
    again = FakeMail(on_screen=True, opens_with=("post_click", "mouse_click"), **outlook)
    assert attach(monkeypatch, tmp_path, deck, again).ok
    assert presses(again) == ["post_click"]
    assert "attach: post_click first on the attach button" in caplog.text


def test_the_remembered_press_is_per_browser_and_site(monkeypatch, fast, deck, tmp_path):
    assert attach(monkeypatch, tmp_path, deck, FakeMail(on_screen=True, opens_with=("invoke",))).ok
    brave = FakeMail(on_screen=True, opens_with=("invoke",), app="brave",
                     title="Compose Mail - Gmail - Brave")
    assert attach(monkeypatch, tmp_path, deck, brave).ok
    assert presses(brave) == ["post_click", "invoke"]  # Gmail's usual order: nothing learned in Brave yet
    outlook = FakeMail(on_screen=True, opens_with=("post_click",), service="outlook",
                       title="Mail - Outlook - Google Chrome")
    assert attach(monkeypatch, tmp_path, deck, outlook).ok
    assert presses(outlook) == ["invoke", "invoke", "post_click"]


def test_a_remembered_real_click_comes_first_without_asking_again(monkeypatch, fast, deck, tmp_path,
                                                                  no_session_mouse):
    asked = Asked(True)
    assert attach(monkeypatch, tmp_path, deck, FakeMail(on_screen=True, opens_with=("mouse_click",)), asked).ok
    assert len(asked.requests) == 1
    again = FakeMail(on_screen=True, opens_with=("mouse_click",))
    asked2 = Asked(True)
    assert attach(monkeypatch, tmp_path, deck, again, asked2).ok
    assert presses(again) == ["mouse_click"] and not asked2.requests


def test_when_the_remembered_press_fails_the_usual_order_follows_and_invoke_is_trusted_again(monkeypatch, fast, deck,
                                                                                           tmp_path):
    assert attach(monkeypatch, tmp_path, deck, FakeMail(on_screen=True, opens_with=("post_click",))).ok
    now_invoke = FakeMail(on_screen=True, opens_with=("invoke",))
    assert attach(monkeypatch, tmp_path, deck, now_invoke).ok
    assert presses(now_invoke) == ["post_click", "invoke"]
    third = FakeMail(on_screen=True, opens_with=("invoke",))
    assert attach(monkeypatch, tmp_path, deck, third).ok
    assert presses(third) == ["invoke"]


def test_each_press_waits_less_than_before():
    assert webmail.PRESS_WAITS == {"invoke": 5.0, "invoke_again": 4.0, "post_click": 3.0, "mouse_click": 6.0}
    assert sum(webmail.PRESS_WAITS[h] for h in ("invoke", "invoke_again", "post_click")) == 12.0  # was 15 s


# =========================================================================== Outlook on this PC


def test_outlook_attaches_a_copy_of_a_file_open_in_powerpoint(tmp_path, deck, layer):
    doc = OpenDoc(deck)
    com = layer(powerpoint=app_with("Presentations", doc))
    result = run("office.outlook_draft", {"subject": "Deck", "attachments": [str(deck)]}, ctx_for(tmp_path))
    assert result.ok
    mail, = com.running[office.OUTLOOK].mails
    attached, = mail.displays[0][5]
    assert in_attach_folder(attached) and Path(attached).name == deck.name and "attached a copy" in result.summary


class LockingOutlook(FakeOutlook):
    """Outlook that cannot read files a test has marked as locked by another program."""
    locked: set = set()

    def CreateItem(self, kind):
        mail = super().CreateItem(kind)
        add = mail.Attachments.Add

        def guarded(path):
            if Path(path).resolve() in self.locked:
                raise FakeComError(0x80070020, "in use")
            add(path)

        mail.Attachments = SimpleNamespace(Add=guarded)
        mail.Close = lambda how: setattr(mail, "closed", how)
        return mail


def test_outlook_attaches_a_copy_of_a_file_another_program_locks(tmp_path, deck, layer):
    com = layer()
    LockingOutlook.locked = {deck.resolve()}
    com.factories[office.OUTLOOK] = LockingOutlook
    result = run("office.outlook_draft", {"subject": "Deck", "attachments": [str(deck)]}, ctx_for(tmp_path))
    assert result.ok
    mail, = com.running[office.OUTLOOK].mails
    attached, = mail.displays[0][5]
    assert in_attach_folder(attached) and Path(attached).name == deck.name


@windows_only
def test_outlook_says_why_when_a_locked_file_cannot_be_copied(tmp_path, deck, layer):
    com = layer()
    LockingOutlook.locked = {deck.resolve()}
    com.factories[office.OUTLOOK] = LockingOutlook
    with Lock(deck):
        result = run("office.outlook_draft", {"subject": "Deck", "attachments": [str(deck)]}, ctx_for(tmp_path))
    assert not result.ok and result.data["reason"] == "file_in_use"
    assert "locked" in result.error and "Close it there" in result.error
    mail, = com.running[office.OUTLOOK].mails
    assert not mail.displays and mail.closed == 1  # the draft was discarded, never shown


@windows_only
def test_outlook_says_why_when_a_file_open_in_office_cannot_be_copied_or_closed(tmp_path, deck, layer):
    doc = OpenDoc(deck, copies=False)
    doc.Close = lambda *a: (_ for _ in ()).throw(FakeComError(0x80004005, "busy"))
    com = layer(powerpoint=app_with("Presentations", doc))
    with Lock(deck):
        result = run("office.outlook_draft", {"subject": "Deck", "attachments": [str(deck)]}, ctx_for(tmp_path))
    assert not result.ok and result.data["reason"] == "file_in_use" and "PowerPoint" in result.error
    assert office.OUTLOOK not in com.running  # no draft was started


# =========================================================================== the whole job, through the runner


def make_runner(tmp_path) -> SkillRunner:
    (tmp_path / "Documents").mkdir(exist_ok=True)
    r = SkillRunner(settings(), home=tmp_path)
    r.drafts = DraftTracker("make a presentation about solar power and email it in gmail")
    return r


def call(r: SkillRunner, name: str, args: dict) -> dict:
    return asyncio.run(r.call(name, args, mode="background"))


def test_files_find_answers_at_once_for_a_deck_voxling_made_and_never_saved(tmp_path, layer, monkeypatch, caplog):
    layer()
    r = make_runner(tmp_path)
    made = call(r, "office.ppt_new", {"slides": [{"title": "Solar power"}, {"title": "Costs", "bullets": ["x"]}]})
    assert made["status"] == DONE
    walked: list = []
    from voxling.skills import files

    monkeypatch.setattr(files._Find, "scan", lambda self, *a, **kw: walked.append(1))
    caplog.set_level("INFO")
    out = call(r, "files.find", {"extensions": ["pptx"]})
    assert out["status"] == DONE and out["data"]["source"] == "made" and not walked
    assert out["data"]["open_unsaved"] == [{"name": "Presentation1", "app": "PowerPoint", "title": "Solar power"}]
    assert 'put "Presentation1" in attachments' in out["summary"] and "office.ppt_save" in out["summary"]
    assert "answered by the files Voxling made in this conversation" in caplog.text
    by_title = call(r, "files.find", {"name": "*solar*"})
    assert by_title["data"]["source"] == "made"
    again = call(r, "files.find", {"extensions": ["pptx"]})  # the same call again: the disk is searched
    assert again["data"].get("source") != "made" and walked


def test_files_find_looks_at_the_disk_for_other_files_text_and_folders(tmp_path, layer):
    layer()
    r = make_runner(tmp_path)
    call(r, "office.ppt_new", {"slides": [{"title": "Solar power"}]})
    for args in ({"name": "*budget*"}, {"extensions": ["xlsx"]}, {"extensions": ["pptx"], "text": "solar"},
                 {"extensions": ["pptx"], "scope": "current_folder"},
                 {"extensions": ["pptx"], "folder": str(tmp_path / "Documents")}):
        out = call(r, "files.find", args)
        assert (out.get("data") or {}).get("source") != "made", args


def test_a_saved_file_voxling_made_is_found_by_its_name_and_attached_by_its_bare_name(tmp_path, layer):
    layer()
    r = make_runner(tmp_path)
    folder = tmp_path / "Work"
    folder.mkdir()
    wrote = call(r, "files.write", {"path": str(folder / "Summary notes.txt"), "text": "notes"})
    assert wrote["status"] == DONE
    path = wrote["data"]["path"]
    out = call(r, "files.find", {"name": "summary"})
    assert out["data"]["source"] == "made" and [m["path"] for m in out["data"]["matches"]] == [path]
    assert out["data"]["complete"] is True and path in out["summary"]
    ctx = SkillContext(settings=settings(), home=tmp_path, made=(path,))
    prepared = asyncio.run(REGISTRY["office.outlook_draft"].prepare_fn({"attachments": ["Summary notes"]}, ctx))
    assert prepared["attachments"] == [path]


def savable(com: FakeCom) -> None:
    """The fake PowerPoint's decks can be saved (SaveAs) and copied (SaveCopyAs), like real ones."""
    for deck in com.running[office.POWERPOINT].decks:
        def save_as(path, fmt=None, deck=deck):
            Path(path).write_bytes(b"PK\x03\x04saved deck")
            deck.FullName, deck.Path, deck.Name = str(path), str(Path(path).parent), Path(path).name

        deck.SaveAs = save_as
        deck.SaveCopyAs = lambda path, fmt=None: Path(path).write_bytes(b"PK\x03\x04copy of the open deck")
        deck.Saved = True


def test_the_made_files_use_the_same_key_as_office():
    from voxling.skills import runner

    assert runner.SAVED_FIRST_KEY == office.SAVED_FIRST_KEY


def test_a_saved_deck_is_no_longer_reported_as_never_saved(tmp_path, layer):
    com = layer()
    r = make_runner(tmp_path)
    call(r, "office.ppt_new", {"slides": [{"title": "Solar power"}]})
    savable(com)
    saved = call(r, "office.ppt_save", {"presentation": "Presentation1", "path": "Solar power.pptx"})
    assert saved["status"] == DONE, saved
    assert [m["path"] for m in r.made] == [saved["data"]["path"]]
    out = call(r, "files.find", {"extensions": ["pptx"]})
    assert "open_unsaved" not in out["data"] and out["data"]["count"] == 1


def test_mail_with_files_attaches_the_deck_voxling_just_made_without_a_search(monkeypatch, fast, launched, tmp_path,
                                                                           layer):
    """The 19 Dec job, done the fast way: the whole-job skill finds the unsaved deck by what Voxling made, the
    mail skill saves it first, and the file open in PowerPoint goes in as a copy with its name."""
    com = layer()
    pc(monkeypatch, installed=(CHROME,))
    fake = FakeMail()
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    r = make_runner(tmp_path)
    assert call(r, "office.ppt_new", {"slides": [{"title": "Solar power"}]})["status"] == DONE
    savable(com)
    out = call(r, "web.mail_with_files", {"service": "gmail", "find": [{"type": "powerpoint"}],
                                          "subject": "The deck"})
    assert out["status"] == DONE and out["ok"], out["summary"]
    saved = tmp_path / "Documents" / "Voxling" / "Solar power.pptx"  # named after its first slide's title
    assert saved.is_file() and fake.attached == [saved.name]
    assert in_attach_folder(fake.typed)  # still open in PowerPoint: a copy went in
    assert Path(fake.typed).read_bytes() == b"PK\x03\x04copy of the open deck"
    assert "had never been saved" in out["summary"] and "attached a copy" in out["summary"]
    # Saved on the way: the conversation now knows it as a saved file, not as a deck never saved.
    assert [m["path"] for m in r.made] == [str(saved)]
    found = call(r, "files.find", {"name": "solar"})
    assert found["data"]["source"] == "made" and found["data"]["matches"][0]["path"] == str(saved)
    assert "open_unsaved" not in found["data"]


# =========================================================================== what the model is told


def test_the_prompts_say_to_attach_a_made_deck_by_name_and_that_open_files_are_fine():
    from voxling.brain.live.prompt import _SKILLS as LIVE_SKILLS
    from voxling.brain.prompt import DOCUMENT_WORKFLOW, _SKILLS

    text = " ".join(DOCUMENT_WORKFLOW.split())
    assert "office.ppt_new" in text and "data.presentation" in text and "Presentation1" in text
    assert "Voxling attaches a copy" in text and "Never search (files.find) for a file Voxling made" in text
    for line in (_SKILLS, LIVE_SKILLS):
        assert "use it for any email with a file Voxling made" in " ".join(line.split())


def test_the_catalogue_stays_within_its_budget():
    assert len(catalogue(load_all()).encode()) <= CATALOGUE_BUDGET


# =========================================================================== real Office (hidden, private)

from tests.test_skills_office import _installed, private_com  # noqa: E402,F401 - the private instance fixture


@pytest.mark.skipif(not _installed("Excel.Application"), reason="real Office: Excel is not installed")
def test_real_excel_a_workbook_kept_open_goes_in_as_a_copy_with_its_unsaved_edits(private_com, monkeypatch, fast,
                                                                                 tmp_path):
    """A private, invisible Excel (never the user's, no window): make a workbook, save it, change a cell without
    saving, keep it open, and attach it. The copy has the workbook's name, opens as a workbook, holds the unsaved
    change, and the open workbook is still open and unchanged on disk. Word and PowerPoint hand every caller the
    one running instance, so they are only checked like this when the user has neither open."""
    import zipfile

    ctx = ctx_for(tmp_path)
    made = run("office.excel_new", {"values": [["Item", "Cost"], ["Panels", 1200]], "header": True}, ctx)
    assert made.ok, made.summary
    book = tmp_path / "Real budget.xlsx"
    saved = run("office.excel_save", {"path": str(book), "workbook": made.data["workbook"]}, ctx)
    assert saved.ok and book.is_file(), saved.summary
    on_disk = book.read_bytes()
    filled = run("office.excel_fill", {"workbook": "Real budget.xlsx", "values": [["Inverter", 777]], "start": "A3"},
                 ctx)
    assert filled.ok, filled.summary
    fake = FakeMail()
    result = attach(monkeypatch, tmp_path, book, fake)
    assert result.ok and result.verified is True and fake.attached == [book.name], result.summary
    copy = Path(fake.typed)
    assert in_attach_folder(copy) and copy.name == book.name and "attached a copy" in result.summary
    with zipfile.ZipFile(copy) as z:
        assert "xl/workbook.xml" in z.namelist()
        cells = z.read("xl/sharedStrings.xml").decode("utf-8") if "xl/sharedStrings.xml" in z.namelist() else ""
        sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "Inverter" in cells + sheet and "777" in sheet  # the change not saved yet is in the copy
    assert book.read_bytes() == on_disk  # the user's file was not saved over
    listed = run("office.excel_list", {}, ctx)
    assert any(b["name"] == book.name for b in listed.data["workbooks"])  # still open
