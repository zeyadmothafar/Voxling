"""The Explorer-to-Outlook workflow with synthetic slides, fake devices and fake COM."""
import asyncio
import json
import threading

import pytest

from tests.test_brain_loop import make as make_brain
from tests.test_live_session import call_tool, make, say_line
from tests.test_live_tools import call_skill
from tests.test_skills_office import FakeCom, FakeOutlook, FakePowerPoint, make_pptx
from voxling.brain.live.prompt import system_instruction
from voxling.skills import files, office
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import CATALOGUE_BUDGET, catalogue


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    folder = tmp_path / "Project"
    folder.mkdir()
    deck = make_pptx(folder / "Q3 Review.pptx", [
        {"title": "Background", "notes": "Context " * 350},
        {"title": "Final decision", "notes": "Open the Riyadh office in June."},
    ])
    (folder / "~$Q3 Review.pptx").touch()
    (folder / "Budget.xlsx").touch()
    (folder / "archive").mkdir()
    (folder / "archive" / "old.pptx").touch()
    opened = []
    main = threading.get_ident()

    def current(ctx):
        assert threading.get_ident() != main, "Explorer lookup blocked the audio loop"
        return folder

    monkeypatch.setattr(SkillContext, "current_folder", current)
    monkeypatch.setattr(files, "OPENER", lambda p: (opened.append(p) is None, ""))
    monkeypatch.setattr(files, "_deck_in_front", lambda path: path == deck)
    monkeypatch.setattr(office, "_app_running", lambda app: False)
    outlook = FakeOutlook()
    previous = office.use_com_layer(FakeCom(outlook=outlook))
    try:
        yield deck, opened, outlook.mails
    finally:
        office.use_com_layer(previous)


def test_default_catalogue_keeps_the_fields_for_a_one_call_draft():
    listing = catalogue(load_all())
    assert len(listing.encode()) <= CATALOGUE_BUDGET
    signatures = {s.split("(")[0]: s.split(")")[0] for s in listing.splitlines()}
    for name in ("office.outlook_draft", "web.email"):
        assert "subject?" in signatures[name] and "body?" in signatures[name]
    assert "extensions?" in signatures["files.find"] and "scope?" in signatures["files.find"]
    assert "show?" in signatures["office.ppt_read"]
    assert "theme?" in signatures["office.ppt_update"] and "rtl?" in signatures["office.ppt_new"]
    assert "alt_text?" in signatures["office.add_image"] and "aspect_ratio?" in signatures["images.generate"]
    from voxling.brain.live import topics

    assert '"scope":"current_folder"' in topics.RULES["files"]  # the live model reads it with the rules tool


def test_live_language_and_theme_revisions_stay_in_one_deck(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    app = FakePowerPoint()
    previous = office.use_com_layer(FakeCom(powerpoint=app))

    async def scenario():
        h = make(skills=load_all())
        await h.session.start()
        try:
            await say_line(h, "Make a presentation on solar panels")
            original = {"slides": [{"title": "Solar"}, {"title": "Power", "bullets": ["Light"]}]}
            assert (await call_skill(h, "one", name="office.ppt_new", args=original))["ok"]
            deck, = app.decks
            again = await call_skill(h, "again", name="office.ppt_new", args=original)
            assert again["ok"] and again["skill"] == "office.ppt_update" and len(app.decks) == 1  # edits, never a 2nd deck
            await say_line(h, "Switch it to Arabic")
            # A mistaken second creation must edit the original, keeping the slide objects.
            before = deck.slides[1]
            arabic = {"slides": [{"title": "الشمس"}, {"title": "الطاقة", "bullets": ["الضوء"]}]}
            changed = await call_skill(h, "two", name="office.ppt_new", args=arabic)
            assert changed["ok"] and changed["skill"] == "office.ppt_update"
            assert len(app.decks) == 1 and before is deck.slides[1]
            assert before.Shapes.Item(2).TextFrame.TextRange.Text == "الضوء"
            assert deck.LayoutDirection == office._PP_DIRECTION_RTL
            await say_line(h, "Make it an orange and black theme")
            style = await call_skill(h, "style", name="office.ppt_update", args={"theme": {"accent": "#FF7900"}})
            assert style["ok"] and len(app.decks) == 1
            for slide in deck.slides:
                assert slide.Background.Fill.ForeColor.RGB == 0x101010
                assert slide.Shapes.Item(1).TextFrame.TextRange.Font.Color.RGB == 0x0079FF
            assert before.Shapes.Item(2).TextFrame.TextRange.Font.Color.RGB == 0xFFFFFF
            await say_line(h, "Create a separate presentation in English")
            assert (await call_skill(h, "another", name="office.ppt_new", args={**original, "separate": True}))["ok"]
            assert len(app.decks) == 2
        finally:
            await h.session.stop()

    try:
        asyncio.run(scenario())
    finally:
        office.use_com_layer(previous)


def test_local_deck_preferences_apply_without_uploading_notes(tmp_path, monkeypatch):
    from voxling.brain.memory import save_preferences
    from voxling.core.config import Settings
    from voxling.skills.runner import DraftTracker, SkillRunner

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    assert save_preferences("I prefer blue and black presentations")
    app = FakePowerPoint()
    previous = office.use_com_layer(FakeCom(powerpoint=app))
    runner = SkillRunner(Settings())
    try:
        for request, accent in [("Make a presentation", 0xFFAD59),
                                ("Make an orange and black presentation", 0x0079FF)]:
            runner.drafts = DraftTracker(request)
            out = asyncio.run(runner.call("office.ppt_new", {"slides": [{"title": "Title"}]}, mode="background"))
            assert out["ok"] and "prefer" not in str(out)
            assert app.decks[-1].slides[0].Shapes.Item(1).TextFrame.TextRange.Font.Color.RGB == accent
    finally:
        office.use_com_layer(previous)


def test_live_folder_deck_and_direct_then_wrapped_draft(workspace):
    deck, opened, mails = workspace

    async def main():
        h = make(skills=REGISTRY)
        h.session.tools.skills.home = deck.parents[1]
        await h.session.start()
        try:
            await say_line(h, "Open the presentation in this folder. Draft a summary in Outlook.")
            found = await call_skill(h, "find", name="files.find",
                                     args={"scope": "current_folder", "extensions": ["pptx", "ppt"]})
            assert found["data"]["complete"] and found["data"]["count"] == 1
            path = found["data"]["matches"][0]["path"]
            assert path == str(deck)
            result = await call_skill(h, "open", name="files.open", args={"path": path})
            assert opened == [deck]
            read = await call_skill(h, "read", name="office.ppt_read", args={"path": result["data"]["path"]})
            body = read["data"]["slides"][-1]["notes"]
            assert "Riyadh" in body
            # An undeclared direct call, then a normal call, as seen in the session log.
            empty = await call_tool(h, "default_api:office_outlook_draft", "blank", subject="Review")
            assert not empty["ok"] and "body" in empty["summary"] and not mails
            args = {"subject": "Review", "body": body}
            assert (await call_skill(h, "draft", name="office.outlook_draft", args=json.dumps(args)))["ok"]
            replay = await call_tool(h, "office.outlook_draft", "replay", **args)
            assert replay["data"]["already_opened"]
            revised = await call_skill(h, "revision", name="office.outlook_draft",
                                       args={"subject": "Summary", "body": "Riyadh opens in June."})
            assert not revised["ok"] and "already open" in revised["summary"]
            assert len(mails) == 1 and mails[0].displays == [(False, "", "", "Review", body, [])]
            assert not h.inp.events
            await say_line(h, "Make another copy of that draft.")
            assert (await call_skill(h, "another", name="office.outlook_draft", **args))["ok"]
            assert len(mails) == 2 and mails[1].Body == body
        finally:
            await h.session.stop()

    asyncio.run(main())


@pytest.mark.parametrize(("request_text", "args", "expected"), [
    ("Open the presentation then draft a summary", {}, True),
    ("افتح العرض ولخصه في رسالة", {}, True),
    ("Put Q3 up on my screen", {"show": True}, True),
    ("Just read it", {}, False),
    ("Don't open the deck, just read it", {}, False),
    ("Read the open presentation", {}, False),
])
def test_live_read_without_separate_open(workspace, request_text, args, expected):
    deck, opened, _ = workspace

    async def main():
        h = make(skills=REGISTRY)
        h.session.tools.skills.home = deck.parents[1]
        await h.session.start()
        try:
            await say_line(h, request_text)
            for slide in (1, 2):
                result = await call_skill(h, str(slide), name="office.ppt_read",
                                          args={"path": str(deck), "from_slide": slide, **args})
                assert result["ok"] and result["data"]["slides"]
                assert result["data"].get("foreground", False) is expected
            assert opened == ([deck] if expected else [])
        finally:
            await h.session.stop()

    asyncio.run(main())


def test_show_never_launches_invalid_input_or_runs_in_practice(workspace):
    from voxling.skills.runner import SkillRunner
    from types import SimpleNamespace

    deck, opened, _ = workspace
    runner = SkillRunner(SimpleNamespace(), registry=REGISTRY, home=deck.parents[1])
    program = deck.with_suffix(".exe")
    program.touch()
    for path, mode in ((program, "background"), (deck, "dry-run"), (deck, "guide")):
        response = asyncio.run(runner.call("office.ppt_read", {"path": str(path), "show": True}, mode=mode))
        assert response["status"] != "done"
    assert not opened


def test_planner_gets_the_last_slide_and_retries_do_not_open_more_windows(workspace):
    deck, _, mails = workspace
    draft = 'do office.outlook_draft {"subject":"Review","body":"Riyadh in June"}'
    brain, *_, planner, _checker = make_brain([
        ['do office.ppt_read {"path":"Q3 Review"}'], [draft], [draft, 'done "Draft ready."']
    ], skills=REGISTRY)
    brain.skills.home = deck.parents[1]
    result = asyncio.run(brain.run("Draft a summary of the review.", "background"))
    assert result.state == "done"
    assert "Open the Riyadh office in June." in planner.messages[1][1].text
    assert len(mails) == 1 and mails[0].Body == "Riyadh in June"


def test_uncertain_display_never_retries_blindly(workspace, monkeypatch):
    from tests.test_skills_office import FakeMail
    _, _, mails = workspace

    def uncertain(*args):
        raise TimeoutError()

    monkeypatch.setattr(FakeMail, "Display", uncertain)

    async def main():
        h = make(skills=REGISTRY)
        await h.session.start()
        try:
            first = await call_tool(h, "office.outlook_draft", "first", body="Draft")
            assert first["data"]["draft_state"] == "uncertain"
            retry = await call_skill(h, "second", name="office.outlook_draft", args={"body": "Rephrased"})
            assert not retry["ok"] and len(mails) == 1
        finally:
            await h.session.stop()

    asyncio.run(main())


def test_a_revision_in_a_new_conversation_edits_the_presentation_still_open(tmp_path, monkeypatch):
    from voxling.core.config import Settings
    from voxling.skills.runner import DraftTracker, SkillRunner

    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    app = FakePowerPoint()
    previous = office.use_com_layer(FakeCom(powerpoint=app))
    english = {"slides": [{"title": "Solar"}, {"title": "Power", "bullets": ["Light"]}]}
    arabic = {"slides": [{"title": "الشمس"}, {"title": "الطاقة", "bullets": ["الضوء"]}]}
    try:
        first = SkillRunner(Settings())
        first.drafts = DraftTracker("Make a presentation on solar panels")
        assert asyncio.run(first.call("office.ppt_new", english, mode="background"))["ok"]
        deck, = app.decks
        # A later conversation has a fresh runner that never saw the deck being made.
        later = SkillRunner(Settings())
        later.powerpoint_open = lambda: True
        later.drafts = DraftTracker("Switch it to Arabic")
        out = asyncio.run(later.call("office.ppt_new", arabic, mode="background"))
        assert out["ok"] and out["skill"] == "office.ppt_update" and len(app.decks) == 1
        assert deck.slides[1].Shapes.Item(2).TextFrame.TextRange.Text == "الضوء"
        # With PowerPoint closed there is nothing to edit, so a new deck is made as asked.
        app.decks.clear()
        closed = SkillRunner(Settings())
        closed.powerpoint_open = lambda: False
        closed.drafts = DraftTracker("Switch it to Arabic")
        out = asyncio.run(closed.call("office.ppt_new", arabic, mode="background"))
        assert out["ok"] and out["skill"] == "office.ppt_new"
    finally:
        office.use_com_layer(previous)
