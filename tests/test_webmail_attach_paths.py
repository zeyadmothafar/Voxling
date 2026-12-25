"""Attaching a file Voxling just made to a Gmail / Outlook draft: every way the attach button is pressed, the
user's mouse approval, the log's refusal codes and diagnostics, Outlook on this PC first, and a document that
was never saved.

The browser and the file dialog are the fake of ``test_browser_tasks`` (it can be told which presses open the
chooser, and from which press on); Office is the fake COM of ``test_skills_office``. Nothing starts a browser,
moves the mouse, opens a dialog or touches Office."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_browser_tasks import (BRAVE, CHROME, FakeMail, deck, fast, launched, pc,  # noqa: F401 - fixtures
                                      window)
from tests.test_skills_office import FakeCom
from voxling.skills import office, webmail
from voxling.skills.base import REGISTRY, SkillContext, load_all

load_all()


def settings(**kw) -> SimpleNamespace:
    return SimpleNamespace(**{"web_browser": "", "drive_fallback": "session", "drive_allowed": False,
                              "allow_all": "off", **kw})


class Asked:
    """The user's answers to Voxling's questions (``ctx.events.confirm``)."""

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
    """Like the skill runner: prepare (resolve files, save a never-saved document), then run."""
    skill = REGISTRY[name]

    async def go():
        prepared = await skill.prepare_fn(dict(args), ctx)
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


@pytest.fixture
def com():
    layer = FakeCom()
    previous = office.use_com_layer(layer)
    yield layer
    office.use_com_layer(previous)


def attach(monkeypatch, tmp_path, deck_path, fake, events=None, **kw):  # noqa: F811
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    return run("web.mail_attach", {"attachments": [str(deck_path)]}, ctx_for(tmp_path, events, **kw))


# =========================================================================== pressing the attach button


def test_a_press_while_the_page_still_loads_is_tried_again(monkeypatch, fast, deck, tmp_path, caplog):  # noqa: F811
    """The 14:05 failure's likeliest cause: Gmail shows its paperclip before its scripts are ready, and a press
    then opens nothing. Before, one press and 12 s of waiting ended in no_dialog."""
    fake = FakeMail(on_screen=True, ready_from=2)
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    asked = Asked()
    result = attach(monkeypatch, tmp_path, deck, fake, asked)
    assert result.ok and result.verified is True
    assert [how for name, how in fake.acted if name == "Attach files"] == ["post_click", "invoke"]
    assert not asked.requests  # the mouse was never needed
    assert "attach: invoke on the attach button opened it" in caplog.text


def test_a_posted_click_opens_what_invoke_did_not(monkeypatch, fast, deck, tmp_path, caplog):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=("post_click", "mouse_click"))
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    asked = Asked()
    result = attach(monkeypatch, tmp_path, deck, fake, asked)
    assert result.ok and result.verified is True
    assert ("Attach files", "post_click") in fake.acted and ("Attach files", "mouse_click") not in fake.acted
    assert not asked.requests


def test_a_real_click_comes_last_and_only_with_the_users_yes(monkeypatch, fast, deck, tmp_path, caplog,
                                                              no_session_mouse):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=("mouse_click",))
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    asked = Asked(True)
    result = attach(monkeypatch, tmp_path, deck, fake, asked)
    assert result.ok and result.verified is True and fake.attached == [deck.name]
    presses = [how for name, how in fake.acted if name == "Attach files"]
    assert presses == ["post_click", "invoke", "invoke", "post_click", "mouse_click"]
    assert len(asked.requests) == 1 and asked.requests[0]["kind"] == "drive"
    assert "mouse" in asked.requests[0]["detail"]
    assert no_session_mouse.mouse_ok  # "session" (the default): not asked again until Voxling closes
    assert "attach: mouse_click on the attach button opened it" in caplog.text
    # A second file in the same session: no question.
    fake2 = FakeMail(on_screen=True, opens_with=("mouse_click",))
    asked2 = Asked(True)
    result = attach(monkeypatch, tmp_path, deck, fake2, asked2)
    assert result.ok and not asked2.requests


def test_no_click_when_the_file_window_opened_while_the_user_was_answering(monkeypatch, fast, deck, tmp_path):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=())

    class Late(Asked):
        async def confirm(self, request):
            fake.dialog_open = True  # the browser answered a press after all
            return await super().confirm(request)

    result = attach(monkeypatch, tmp_path, deck, fake, Late(True))
    assert result.ok and result.verified is True and ("Attach files", "mouse_click") not in fake.acted


def test_no_to_the_mouse_is_an_honest_failure(monkeypatch, fast, deck, tmp_path, caplog):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=("mouse_click",))
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    result = attach(monkeypatch, tmp_path, deck, fake, Asked(False))
    assert not result.ok and result.data["reason"] == "mouse_declined"
    assert ("Attach files", "mouse_click") not in fake.acted
    assert "NOT attached" in result.summary and "files.reveal" in result.summary
    assert "did not allow" in str(result.error) and "reason=mouse_declined" in caplog.text


def test_mouse_set_to_never_is_not_asked(monkeypatch, fast, deck, tmp_path):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=("mouse_click",))
    asked = Asked(True)
    result = attach(monkeypatch, tmp_path, deck, fake, asked, drive_fallback="never")
    assert not result.ok and result.data["reason"] == "mouse_off" and not asked.requests
    assert "Settings > Safety" in str(result.error)


@pytest.mark.parametrize("kw", [{"drive_fallback": "always", "drive_allowed": True}, {"allow_all": "session"}])
def test_a_mouse_already_allowed_is_not_asked_again(monkeypatch, fast, deck, tmp_path, kw):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=("mouse_click",))
    asked = Asked(False)
    result = attach(monkeypatch, tmp_path, deck, fake, asked, **kw)
    assert result.ok and not asked.requests


def test_a_click_that_would_land_elsewhere_is_not_made(monkeypatch, fast, deck, tmp_path):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=("mouse_click",), mouse_says="covered")
    result = attach(monkeypatch, tmp_path, deck, fake, Asked(True))
    assert not result.ok and result.data["reason"] == "mouse_unsafe"
    assert ("Attach files", "mouse_click") not in fake.acted and not fake.dialog_open


def test_a_button_with_no_place_on_screen_is_never_clicked(monkeypatch, fast, deck, tmp_path):  # noqa: F811
    fake = FakeMail(on_screen=False, opens_with=("mouse_click",))
    asked = Asked(True)
    result = attach(monkeypatch, tmp_path, deck, fake, asked)
    assert not result.ok and result.data["reason"] == "no_dialog" and not asked.requests
    assert not any(how in ("post_click", "mouse_click") for _n, how in fake.acted)


def test_outlook_on_the_web_menu_item_gets_the_same_presses(monkeypatch, fast, deck, tmp_path):  # noqa: F811
    fake = FakeMail(title="Mail - Outlook - Microsoft Edge", app="msedge", service="outlook", menu_first=True,
                    on_screen=True, ready_from=2)
    result = attach(monkeypatch, tmp_path, deck, fake)
    assert result.ok and result.verified is True and ("Browse this computer", "invoke") in fake.acted


def test_the_log_says_what_was_pressed_and_what_appeared_but_nothing_personal(monkeypatch, fast, deck, tmp_path,
                                                                             caplog):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=())
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    result = attach(monkeypatch, tmp_path, deck, fake, Asked(True))
    assert not result.ok and result.data["reason"] == "no_dialog"
    text = caplog.text
    assert "attach: 1 attach control(s); chosen role=button id=:r7 actions=focus,invoke size=24x24" in text
    assert "attach: invoke on the attach button was done, nothing opened" in text
    assert "attach: nothing opened after post_click, invoke, invoke_again, post_click_again, mouse_click" in text
    assert "attach: windows that appeared: none" in text and "reason=no_dialog" in text
    assert deck.name not in text and deck.stem not in text and "Gmail" not in text and "Attach files" not in text


def test_the_windows_that_appeared_are_named_by_class_and_program(monkeypatch, fast, deck, tmp_path, caplog):  # noqa: F811
    fake = FakeMail(on_screen=True, opens_with=())
    shown = {"n": 0}

    def top():  # a window (say a dialog the matcher missed) shows up after the first press
        shown["n"] += 1
        return {100} if shown["n"] == 1 else {100, 555}

    fake.top_windows = top
    fake.window_kinds = lambda hwnds: [f"#32770/chrome.exe" for _ in hwnds]
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    attach(monkeypatch, tmp_path, deck, fake, Asked(False))
    assert "attach: windows that appeared: #32770/chrome.exe" in caplog.text


def test_the_win32_log_words_hold_no_personal_text():
    assert webmail._safe_word("Chrome_WidgetWin_1") == "Chrome_WidgetWin_1"
    assert webmail._safe_word("C:\\Users\\sam\\deck.pptx") == "C:Userssamdeck.pptx"[:32]
    assert webmail._safe_word("") == "-"


# =========================================================================== refusal codes in the log


@pytest.mark.parametrize("args, code", [
    ({"attachments": ["Document2.docx"]}, "not_a_file"),
    ({"subject": r"C:\Users\sam\Documents\Deck.pptx", "attachments": ["DECK"]}, "path_in_field"),
    ({"subject": "a\nb"}, "subject_lines"),
    ({"service": "yahoo"}, "unknown_service"),
])
def test_every_refusal_has_a_short_code_in_the_log(monkeypatch, fast, launched, deck, tmp_path, caplog, args,
                                                   code):  # noqa: F811
    """14:04:59: "web.mail_draft: ok=False ... reason=refused" after 0.00 s. It was the unsaved Document2."""
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("acted after a refusal"))
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    args = {k: ([str(deck)] if v == ["DECK"] else v) for k, v in args.items()}
    result = asyncio.run(REGISTRY["web.mail_draft"].run(args, ctx_for(tmp_path)))
    assert not result.ok and result.data["reason"] == code
    assert f"web.mail_draft: ok=False verified=None reason={code}" in caplog.text
    assert "Document2" not in caplog.text and "Deck" not in caplog.text and not launched


def test_private_mode_refusal_has_its_code(monkeypatch, fast, deck, tmp_path, caplog):  # noqa: F811
    from voxling.core import private

    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("uploaded in private mode"))
    caplog.set_level("INFO", logger="voxling.skills.webmail")
    private.start(local=True)
    result = asyncio.run(REGISTRY["web.mail_attach"].run({"attachments": [str(deck)]}, ctx_for(tmp_path)))
    assert not result.ok and "reason=private_upload" in caplog.text


# =========================================================================== Outlook on this PC first


def test_outlook_means_outlook_on_this_pc_when_it_is_set_up(monkeypatch, fast, launched, deck, tmp_path, com):  # noqa: F811
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("used the browser"))
    result = run("web.mail_draft", {"service": "outlook", "to": ["sam@example.com"], "subject": "Deck",
                                    "body": "Attached.", "attachments": [str(deck)]}, ctx_for(tmp_path))
    assert result.ok and "has not been sent" in result.summary, result.summary
    assert "Outlook on this PC" in result.summary and not launched
    mail, = com.running[office.OUTLOOK].mails  # Attachments.Add through Outlook itself, counted back by the skill
    assert mail.displays[0][5] == [str(deck.resolve())] and result.data["attachments"] == 1


def test_outlook_on_the_web_when_the_user_says_so(monkeypatch, fast, launched, deck, tmp_path, com):  # noqa: F811
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: True)
    fake = FakeMail(title="Mail - Outlook - Google Chrome", service="outlook", menu_first=True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"service": "outlook", "on_the_web": True, "subject": "Deck",
                                    "attachments": [str(deck)]}, ctx_for(tmp_path))
    assert result.ok and launched and launched[0][1].startswith("https://outlook.office.com/")
    assert office.OUTLOOK not in com.running


def test_outlook_on_the_web_when_classic_outlook_will_not_start(monkeypatch, fast, launched, deck, tmp_path, com):  # noqa: F811
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: True)
    com.not_installed.add(office.OUTLOOK)
    fake = FakeMail(title="Mail - Outlook - Google Chrome", service="outlook", menu_first=True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    result = run("web.mail_draft", {"service": "outlook", "subject": "Deck", "attachments": [str(deck)]},
                 ctx_for(tmp_path))
    assert result.ok and launched


def test_gmail_never_goes_to_outlook(monkeypatch, fast, launched, deck, tmp_path, com):  # noqa: F811
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "OUTLOOK_DESKTOP", lambda: True)
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: FakeMail())
    result = run("web.mail_draft", {"service": "gmail", "subject": "Deck", "attachments": [str(deck)]},
                 ctx_for(tmp_path))
    assert result.ok and launched and office.OUTLOOK not in com.running


def test_the_outlook_setup_check_reads_only_the_registry(monkeypatch):
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows registry")
    assert office._outlook_desktop_windows() in (True, False)  # never starts Outlook


# =========================================================================== a document Voxling made, not saved


def _new_unsaved_document(ctx) -> str:
    made = asyncio.run(REGISTRY["office.word_new"].run({"title": "Financial summary: 2026",
                                                         "paragraphs": [{"text": "Assets and debts."}]}, ctx))
    assert made.ok and "path" not in made.data  # without path it stays open and unsaved
    return made.data["document"]


def test_an_unsaved_document_is_saved_then_attached_to_gmail(monkeypatch, fast, launched, tmp_path, com,
                                                              caplog):  # noqa: F811
    """14:04: office.word_new made "Document2" (no path); the model attached "Document2.docx", which is no
    file, and the call was refused before anything opened."""
    ctx = ctx_for(tmp_path)
    name = _new_unsaved_document(ctx)
    pc(monkeypatch, installed=(CHROME,))
    fake = FakeMail(page_subject="Summary")
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: fake)
    caplog.set_level("INFO")
    result = run("web.mail_draft", {"service": "gmail", "subject": "Summary", "attachments": [f"{name}.docx"]},
                 ctx)
    saved = tmp_path / "Documents" / "Financial summary 2026.docx"
    assert result.ok and result.verified is True, result.summary
    assert saved.is_file() and fake.attached == [saved.name]
    assert f"{name} had never been saved, so Voxling saved it to {saved}" in result.summary
    assert "Financial" not in caplog.text


def test_an_unsaved_document_is_saved_then_attached_in_outlook(tmp_path, com):
    ctx = ctx_for(tmp_path)
    name = _new_unsaved_document(ctx)
    result = run("office.outlook_draft", {"subject": "Summary", "attachments": [name]}, ctx)
    saved = tmp_path / "Documents" / "Financial summary 2026.docx"
    assert result.ok and saved.is_file()
    mail, = com.running[office.OUTLOOK].mails
    # Still open in Word after the save: a copy with the same name goes in, from Voxling's attach folder.
    attached, = mail.displays[0][5]
    assert Path(attached).name == saved.name and Path(attached).parent.parent == office.attach_dir()
    assert Path(attached).read_bytes() == saved.read_bytes()
    assert "saved it to" in result.summary and "attached a copy" in result.summary


def test_a_name_that_is_no_open_document_is_still_refused(monkeypatch, fast, launched, tmp_path, com):  # noqa: F811
    ctx = ctx_for(tmp_path)
    _new_unsaved_document(ctx)
    pc(monkeypatch, installed=(CHROME,))
    monkeypatch.setattr(webmail, "MAIL_UI", lambda: pytest.fail("acted"))
    result = run("web.mail_draft", {"service": "gmail", "attachments": ["Budget.xlsx"]}, ctx)
    assert not result.ok and result.data["reason"] == "not_a_file" and not launched
    assert not list((tmp_path / "Documents").glob("*.docx"))


def test_practice_saves_nothing(tmp_path, com):
    ctx = ctx_for(tmp_path)
    name = _new_unsaved_document(ctx)
    ctx.mode = "dry-run"
    prepared = asyncio.run(REGISTRY["office.outlook_draft"].prepare_fn({"attachments": [name]}, ctx))
    assert Path(prepared["attachments"][0]).name == name and office.SAVED_FIRST_KEY not in prepared
    assert not list((tmp_path / "Documents").glob("*.docx"))


def test_a_saved_file_from_word_new_is_handed_over_as_its_full_path(tmp_path, com):
    ctx = ctx_for(tmp_path)
    made = asyncio.run(REGISTRY["office.word_new"].run({"title": "Notes", "paragraphs": [{"text": "x"}],
                                                         "path": "Notes.docx"}, ctx))
    assert made.ok and Path(made.data["path"]).is_absolute() and Path(made.data["path"]).is_file()
    assert made.data["path"] in made.summary


# =========================================================================== what the model is told


def test_the_prompts_tell_the_model_how_to_attach_a_file_it_just_made():
    from voxling.brain.prompt import DOCUMENT_WORKFLOW

    text = " ".join(DOCUMENT_WORKFLOW.split())
    assert "data.path" in text and "attachments" in text
    assert "office.outlook_draft" in text and "on_the_web" in text
    schema = REGISTRY["web.mail_draft"].params["properties"]
    assert "on_the_web" in schema and "data.path" in schema["attachments"]["description"]
    assert "data.path" in REGISTRY["office.outlook_draft"].params["properties"]["attachments"]["description"]
