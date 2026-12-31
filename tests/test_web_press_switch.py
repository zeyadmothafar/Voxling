"""The switch for pressing and typing on a web page by the page's structure (``core.features.WEB_PRESS_AND_TYPE``).

Off, which is what this release ships, ``web.press`` and ``web.type`` are not skills: no name reaches them, nothing in
the model's instructions names them, and the "press" of ``web.pick`` presses nothing. Scrolling and opening stay.
Nothing here touches a browser: the page is a fake that fails the test if anything reads or touches it."""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from voxling.core import features
from voxling.core.config import Settings
from voxling.skills import web_act, web_go
from voxling.skills.base import REGISTRY, SkillContext, SkillResult, load_all
from voxling.skills import runner as skills_runner
from voxling.skills.runner import DraftTracker, SkillRunner, catalogue

ROOT = Path(__file__).resolve().parents[1]
GONE = ("web.press", "web.type")
BOTH = pytest.mark.parametrize("switch", ["press_and_type_off", "press_and_type_on"])


def ctx() -> SkillContext:
    return SkillContext(settings=Settings())


@pytest.fixture(autouse=True)
def _no_page_may_be_touched(monkeypatch):
    def touched(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the page was read or touched")
    monkeypatch.setattr(web_act, "HANDS", touched)
    monkeypatch.setattr(web_act, "_read", touched)
    load_all()


class Asker:
    def __init__(self) -> None:
        self.requests: list[dict] = []

    async def __call__(self, request: dict) -> bool:
        self.requests.append(request)
        return True


def call(name: str, args: dict[str, Any], said: str = "press the button") -> tuple[dict, Asker]:
    """The call as a model makes it, through the runner, with the whole registry."""
    runner = SkillRunner(Settings(), None, registry=REGISTRY)
    runner.drafts = DraftTracker(said)
    asker = Asker()
    return asyncio.run(runner.call(name, args, mode="background", confirm=asker)), asker


# --------------------------------------------------------------------------- what this release ships


def test_this_release_ships_with_pressing_and_typing_switched_off():
    # read from the file itself, so no test that switches it for its own run can make this pass
    tree = ast.parse((ROOT / "src" / "voxling" / "core" / "features.py").read_text(encoding="utf-8"))
    values = {t.id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
              for t in node.targets if isinstance(t, ast.Name)}
    # (every switch of the file, and every one off: the two shortcuts of the on-screen worker on a web page are
    # held by tests/test_screen_web.py)
    assert values == {"WEB_PRESS_AND_TYPE": False, "WEB_ONE_PRESS_ENDING": False, "WEB_SITE_SEARCH_FLOW": False}
    assert features.WEB_PRESS_AND_TYPE is False and web_act.switched_on() is False
    assert not any(name in REGISTRY for name in GONE)


def test_the_switch_is_a_constant_no_setting_or_call_of_a_model_reaches():
    assert not any("press" in name.lower() and "web" in name.lower() for name in vars(Settings()))
    source = (ROOT / "src" / "voxling" / "skills" / "web_act.py").read_text(encoding="utf-8")
    assert source.count("switch(features.WEB_PRESS_AND_TYPE)") == 1  # the one call in the app: with the constant
    for path in (ROOT / "src" / "voxling").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name not in ("features.py", "web_act.py"):
            assert "web_act.switch(" not in text and "WEB_PRESS_AND_TYPE =" not in text, path.name


# --------------------------------------------------------------------------- off: no name reaches a press or a typed value


@pytest.mark.usefixtures("press_and_type_off")
@pytest.mark.parametrize("name", [*GONE, "web.Press", "WEB.TYPE", "web_press", "web_type", " web.press", "web.press ",
                                  "web.click", "web.fill", "web.act", "press", "type"])
def test_off_no_name_reaches_a_skill_that_presses_or_types_on_a_page(name):
    assert name not in REGISTRY
    out, asker = call(name, {"text": "Show more", "field": "search"})
    assert out["ok"] is False and out.get("status") != "done" and asker.requests == []


@pytest.mark.usefixtures("press_and_type_off")
def test_off_the_only_web_skills_that_work_on_the_page_in_front_scroll_and_open():
    assert REGISTRY["web.scroll"] is web_act._scroll_skill and REGISTRY["web.pick"] is web_go._skill
    assert not any(skill in (web_act._press_skill, web_act._type_skill) for skill in REGISTRY.values())
    assert not any("press" in n or "type" in n or "click" in n or "fill" in n for n in REGISTRY if n.startswith("web."))


@pytest.mark.usefixtures("press_and_type_off")
@pytest.mark.parametrize("args", [
    {"action": "press", "text": "More"}, {"action": "press", "which": "the Reviews tab"},
    {"action": "press", "text": "Buy now", "nth": 2}, {"action": "press"},
    {"action": "press", "text": "Menu", web_act.PLAN: {"class": "menu", "name": "Menu"}},  # a made-up plan
    {"action": "PRESS", "text": "More"}, {"action": "press", "text": "More", "tab": "Tea"},
])
def test_off_the_press_of_web_pick_presses_nothing_and_hands_the_step_to_the_screen(args):
    out, asker = call("web.pick", args)
    said = str(out.get("result") or out.get("summary") or out)
    if str(args.get("action")) == "press":
        assert out["ok"] is False and "screen_job" in said and "Nothing was touched" in said
        assert "web.press" not in said and "web.type" not in said
    else:
        assert out["ok"] is False  # not a known action at all
    assert asker.requests == []  # nothing is pressed, so there is nothing to ask


@pytest.mark.usefixtures("press_and_type_off")
def test_off_the_code_that_presses_and_types_refuses_however_it_is_called():
    skill = REGISTRY["web.pick"]
    press = {"action": "press", "text": "More"}
    prepared = asyncio.run(skill.prepare_fn({**press, web_act.PLAN: {"class": "menu"}}, ctx()))
    # no plan is made (the app's rules may add the programs it works in, a private item: not a plan)
    assert {k: v for k, v in prepared.items() if k != "_programs"} == press
    assert skill.risk(press, ctx()).level == "safe"
    for got in (web_go._do_press(press, ctx()), web_act._press({"text": "More"}, ctx()),
                web_act._press({"text": "More", web_act.PLAN: {"class": "menu", "name": "More"}}, ctx()),
                web_act._plan_press({"text": "More"}, ctx()),
                web_act._type({"field": "search", "text": "tea"}, ctx()),
                web_act._type({"field": "search", "text": "tea", web_act.PLAN: {"class": "search"}}, ctx()),
                web_act._plan_type({"field": "search", "text": "tea"}, ctx())):
        assert isinstance(got, SkillResult) and not got.ok and got.error == web_go.NOT_BY_STRUCTURE
        assert "screen_job" in got.summary and "Nothing was touched" in got.summary
    # the two skill objects still exist in the module, and they refuse too
    for skill, args in ((web_act._press_skill, {"text": "More"}), (web_act._type_skill, {"field": "search", "text": "tea"})):
        prepared = asyncio.run(skill.prepare_fn(dict(args), ctx())) if skill.prepare_fn else args
        assert isinstance(prepared, SkillResult) and not prepared.ok
        assert not asyncio.run(skill.run(dict(args), ctx())).ok


@pytest.mark.usefixtures("press_and_type_off")
def test_off_web_pick_does_not_offer_a_press_and_nothing_the_model_reads_names_the_two_skills():
    from voxling.brain import prompt
    from voxling.brain.live import topics
    from voxling.brain.live.prompt import system_instruction

    pick = REGISTRY["web.pick"]
    assert "press" not in pick.summary and "press" not in pick.params["properties"]["action"]["description"]
    listing = catalogue(REGISTRY)
    texts = {"the catalogue": listing, "the live instruction": system_instruction("background", "en", listing),
             "the worker's instruction": prompt._SKILLS, "the rule about pages": topics.ON_A_PAGE,
             "every topic": "\n".join(topics.RULES.values()), "every summary": "\n".join(s.summary for s in REGISTRY.values()),
             "every argument": "\n".join(str(s.params) for s in REGISTRY.values())}
    for where, text in texts.items():
        assert "web.press" not in text and "web.type" not in text, where
    assert topics.ON_A_PAGE is topics.ON_A_PAGE_OPEN_AND_SCROLL and prompt._SKILLS is prompt._SKILLS_OPEN_AND_SCROLL
    assert prompt._PRESS_AND_TYPE in prompt._SKILLS_ALL and prompt._PRESS_AND_TYPE not in prompt._SKILLS
    assert "web.press" in prompt._SKILLS_ALL and "web.type" in topics.ON_A_PAGE_ALL  # the other wording is still there
    assert "A button or a field on a page: a screen job." in topics.ON_A_PAGE
    assert "web.scroll" in topics.ON_A_PAGE and "web.pick" in topics.ON_A_PAGE and "web.scroll (amount" in prompt._SKILLS
    assert "worked on the screen" in prompt._SKILLS


@pytest.mark.usefixtures("press_and_type_off")
def test_off_scrolling_and_opening_are_still_skills():
    assert {"web.scroll", "web.pick", "web.search", "web.read", "web.links"} <= set(REGISTRY)
    assert REGISTRY["web.scroll"].risk({}, ctx()).level == "safe" and REGISTRY["web.pick"].risk({"which": "first"}, ctx()).level == "safe"
    assert "never act scroll or screen_job" in REGISTRY["web.scroll"].summary


# --------------------------------------------------------------------------- both ways


@BOTH
def test_the_catalogue_fits_its_budget_and_lists_what_exists(request, switch):
    request.getfixturevalue(switch)
    on = switch.endswith("_on")
    listing = catalogue(REGISTRY)
    budget = skills_runner.catalogue_budget(REGISTRY)
    assert budget == skills_runner.CATALOGUE_BUDGET_ALL - (0 if on else skills_runner.PRESS_AND_TYPE_LINES)
    assert len(listing.encode()) == budget  # exact, both ways: the room of the two lines goes with them
    if not on:
        assert budget == skills_runner.CATALOGUE_BUDGET  # what this release starts with
    lines = listing.splitlines()
    assert sum(line.startswith(("web.press(", "web.type(")) for line in lines) == (2 if on else 0)
    theirs = sum(len(line.encode()) + 1 for line in lines if line.startswith(("web.press(", "web.type(")))
    assert theirs == (skills_runner.PRESS_AND_TYPE_LINES if on else 0)
    assert sum(line.startswith(("web.scroll(", "web.pick(")) for line in lines) == 2
    assert all((name in REGISTRY) == on for name in GONE) and web_act.switched_on() == on
    assert ("press" in REGISTRY["web.pick"].summary) == on


@BOTH
def test_the_live_instruction_fits_its_budget(request, switch):
    from tests.test_live_topics import LIVE_INSTRUCTION_BUDGET
    from voxling.brain.live.prompt import system_instruction

    request.getfixturevalue(switch)
    assert len(system_instruction("background", "en", catalogue(REGISTRY)).encode()) <= LIVE_INSTRUCTION_BUDGET


def test_switching_on_and_off_again_leaves_nothing_behind(press_and_type_off):
    before = (set(REGISTRY), REGISTRY["web.pick"].summary, str(REGISTRY["web.pick"].params))
    for _ in range(2):  # twice: a skill is never registered or wrapped a second time
        web_act.switch(True)
        assert all(name in REGISTRY for name in GONE) and web_act.switched_on()
        assert "press More or a tab" in REGISTRY["web.pick"].summary
        web_act.switch(False)
    assert (set(REGISTRY), REGISTRY["web.pick"].summary, str(REGISTRY["web.pick"].params)) == before
    assert not web_act.switched_on() and features.WEB_PRESS_AND_TYPE is False


# --------------------------------------------------------------------------- the real check


@pytest.fixture(scope="module")
def nav():
    spec = importlib.util.spec_from_file_location("real_check_web_navigation_switch", ROOT / "scripts" / "real_checks" / "web_navigation.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


def test_the_real_check_leaves_press_and_type_out_while_they_are_switched_off(nav):
    for name in ("press", "type"):
        part = nav.left_out(name, False)
        assert part == {"state": "not switched on", "why": nav.NOT_ON_WHY} and nav.went_well(part)
        assert nav.left_out(name, True) is None
    for name in ("youtube", "third", "news", "next", "scroll", "section"):
        assert nav.left_out(name, False) is None and nav.left_out(name, True) is None
    assert nav.went_well({"state": "passed"}) and not nav.went_well({"state": "failed"})
    assert not nav.went_well({"state": "nothing to pick"}) and not nav.went_well({})
    assert "features.py" in nav.NOT_ON_WHY and "not switched on" in nav.PLAN
    source = (ROOT / "scripts" / "real_checks" / "web_navigation.py").read_text(encoding="utf-8")
    assert "left_out(name, web_act.switched_on()) or await parts[name]()" in source  # before anything opens for it
    workflow = (ROOT / ".github" / "workflows" / "real-web-check.yml").read_text(encoding="utf-8")
    assert '-eq "not switched on"' in workflow
    # the check on GitHub is where the two are proven: switched on for its own process only, by the check's own flag
    assert workflow.count("--only scroll,section,probe,press,type --with-press-and-type") == 2
    assert "web_act.switch(True)" in source and "WEB_PRESS_AND_TYPE" not in source  # never the release's own switch
