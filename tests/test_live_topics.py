"""The live model's cost per reply: topic rules on demand, the billed token count, frames while busy.

Background (measured against gemini-4-live on 21 Dec 2026, scripts/live_cost_bench.py): every model reply re-reads
the whole context, so the fixed instruction and tool declarations are the main cost of a conversation. Google bills
the per-modality details, not ``promptTokenCount`` (about twice them): checked against AI Studio's bill for
18-20 Dec 2026. All fakes here.
"""
from __future__ import annotations

import pytest

from voxling.brain.live import topics
from voxling.brain.live.base import LiveUsage
from voxling.brain.live.gemini import (CONTEXT_TARGET_TOKENS, CONTEXT_TRIGGER_TOKENS, GeminiLiveBackend, usage_from)
from voxling.brain.live.prompt import system_instruction
from voxling.brain.live.tools import SKILL_TOOL, skill_spec, tool_specs
from voxling.brain.prompt import DOCUMENT_WORKFLOW, INSTALLS_RULE
from voxling.skills.base import FunctionSkill, SkillResult, load_all
from voxling.skills.runner import catalogue
from voxling.brain.live.base import LiveEvent
from tests.test_live_session import call_tool, make, run, until


async def _skill_call(h, call_id, skill):
    h.backend.push(LiveEvent("tool_call", call_id=call_id, name=SKILL_TOOL, args={"name": skill, "args": "{}"}))
    await until(lambda: h.backend.result(call_id) is not None)
    return h.backend.result(call_id)

# The live instruction in background mode with every skill (scripts/live_cost_bench.py --sizes). It was 42,659
# bytes before the topics moved out; keep it from creeping back.
# + 410 on 30 Dec 2026: web.pick's line in the catalogue (64) and the rule that a thing on a web page is picked by
# the page's structure, never clicked by picture (346, tests/test_web_navigation.py).
# + 254 on 30 Dec 2026: the lines of web.scroll, web.press and web.type in the catalogue (190) and their place in
# the rule about web pages (64, tests/test_web_act.py).
LIVE_INSTRUCTION_BUDGET = 25_200 + 410 + 254


def _instruction() -> str:
    return system_instruction("background", "en", catalogue(load_all()))


# --------------------------------------------------------------------------- topics


def test_every_shared_workflow_rule_lands_in_a_topic():
    bullets = topics.workflow_bullets()
    assert len(bullets) == DOCUMENT_WORKFLOW.count("\n- ") + 1
    every = "\n".join(topics.RULES.values())
    for bullet in bullets:
        assert bullet in every, bullet[:60]
    assert INSTALLS_RULE in topics.RULES["installs"]
    assert set(topics.RULES) == set(topics.TOPICS)
    assert all(topics.RULES[t].strip() for t in topics.TOPICS)


def test_the_live_instruction_lists_the_topics_instead_of_their_rules():
    text = _instruction()
    assert len(text.encode("utf-8")) <= LIVE_INSTRUCTION_BUDGET
    for name in topics.TOPICS:
        assert f"{name} (" in text
    assert "They come with the first result of a skill of that kind" in text and "call rules with draw or decks" in text
    # The bulk is gone: the drawing objects, the email and calendar rules...
    assert "draw.picture draws the picture LIVE" not in text
    assert "Corrections to an event" not in text
    assert INSTALLS_RULE not in text
    # ... but the short rules needed often stay (without the web.open one the model typed addresses with act).
    for rule in topics.CORE:
        assert rule in text
    assert "Say done only when you saw the result" in text
    # The typed chat prompt still has all of them.
    from voxling.brain.prompt import system_prompt

    assert "draw.picture draws the picture LIVE" in system_prompt("background", "pixels", "", catalogue(load_all()))


def test_rules_answers_once_per_topic_and_says_to_go_on():
    sent: set[str] = set()
    out = topics.rules_result({"topics": "decks, email"}, sent)
    assert out["ok"] and "office.ppt_new" in out["rules"] and "web.mail_draft" in out["rules"]
    assert "Go on with the request" in out["next"] and sent == {"decks", "email"}
    again = topics.rules_result({"topics": ["decks"]}, sent)
    assert "rules" not in again and again["already_read"] == ["decks"]
    odd = topics.rules_result({"topics": "decks gardening"}, set())
    assert odd["unknown"] == ["gardening"] and "rules" in odd
    bad = topics.rules_result({"topics": ""}, set())
    assert not bad["ok"] and "decks" in bad["error"]


@pytest.mark.parametrize("skill,topic", [
    ("office.ppt_new", "decks"), ("office.word_new", "word"), ("office.excel_sort", "office"), ("office.do", "office"),
    ("office.outlook_draft", "email"), ("web.mail_draft", "email"), ("web.calendar", "calendar"),
    ("web.video_time", "youtube"), ("web.open", "web"), ("draw.picture", "draw"), ("images.generate", "pictures"),
    ("files.find", "files"), ("files.write_code", "code"), ("apps.install", "installs"), ("mcp.claude.ask", "apps"),
    ("system.volume", ""),
])
def test_each_skill_has_its_topic(skill, topic):
    assert topics.topic_of(skill) == topic


def test_a_skill_result_brings_its_rules_once():
    sent: set[str] = set()
    out = topics.with_rules({"ok": True, "skill": "draw.picture"}, sent)
    assert "draw.picture" in out["rules"] and sent == {"draw"}
    assert "rules" not in topics.with_rules({"ok": True, "skill": "draw.picture"}, sent)
    assert topics.with_rules({"ok": True, "skill": "system.volume"}, sent) == {"ok": True, "skill": "system.volume"}


def test_the_app_in_front_brings_its_rules_once():
    sent: set[str] = set()
    topic, text = topics.app_rules("EXCEL", sent)
    assert topic == "office" and "office.excel_sort" in text
    sent.add(topic)
    assert topics.app_rules("excel", sent) == ("", "")
    assert topics.app_rules("notepad", set()) == ("", "")


# --------------------------------------------------------------------------- the tools


def test_the_skill_tool_keeps_its_enum_and_rules_is_offered_with_it():
    # Without the enum the model called skills, and even groups, as tools of their own (bench, 21 Dec 2026).
    spec = skill_spec(["files.open", "files.read"])
    assert spec.parameters["properties"]["name"]["enum"] == ["files.open", "files.read"]
    names = [t.name for t in tool_specs(["files.open"])]
    assert SKILL_TOOL in names and topics.RULES_TOOL in names
    assert topics.RULES_TOOL not in [t.name for t in tool_specs([])]


def _deck_skill():
    async def do(args, ctx):
        return SkillResult(True, "Made the deck.", {"presentation": "Presentation1"}, verified=True, seen="3 slides")

    return FunctionSkill("office.ppt_new", "Create a new PowerPoint deck.", {"type": "object", "properties": {}}, do)


def test_the_live_rules_tool_and_the_first_skill_result():
    async def main():
        h = make(skills={"office.ppt_new": _deck_skill()})
        await h.session.start()
        assert any(t.name == topics.RULES_TOOL for t in h.backend.tools)
        out = await call_tool(h, topics.RULES_TOOL, call_id="r1", topics="email")
        assert out["ok"] and "web.mail_draft" in out["rules"]
        # The model skipped rules for decks: the first deck result brings them, the second does not.
        out = await _skill_call(h, "s1", "office.ppt_new")
        assert out["ok"] and "office.ppt_new" in out["rules"], out
        out = await _skill_call(h, "s2", "office.ppt_new")
        assert "rules" not in out
        assert h.session.tools.rules_sent == {"email", "decks"}
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- what a reply costs


def test_the_meter_books_what_google_bills():
    # A reply of gemini-4-live as Google reports it: promptTokenCount is about twice the details, and a cached count
    # comes too. AI Studio's bill (18-20 Dec 2026) matched the details, with no cache discount.
    meta = {"promptTokenCount": 29215, "responseTokenCount": 220, "thoughtsTokenCount": 81,
            "cachedContentTokenCount": 12000,
            "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 12511}, {"modality": "IMAGE", "tokenCount": 264}],
            "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 58}]}
    assert usage_from(meta) == LiveUsage(in_text=12511, in_image=264, out_audio=58, out_text=81)
    # Without details the totals are all there is: booked as audio, the dearer guess.
    assert usage_from({"promptTokenCount": 10, "responseTokenCount": 5}) == LiveUsage(in_audio=10, out_audio=5)


def test_the_context_trim_is_low_and_sent_on_every_connection():
    assert (CONTEXT_TRIGGER_TOKENS, CONTEXT_TARGET_TOKENS) == (24_000, 14_000)
    be = GeminiLiveBackend(api_key="k" * 39)
    be._handle = "h1"
    for resume in (False, True):
        setup = be.setup_message(resume=resume)["setup"]
        assert setup["contextWindowCompression"] == {"triggerTokens": "24000",
                                                     "slidingWindow": {"targetTokens": "14000"}}


def test_frames_go_at_the_idle_pace_while_a_tool_runs():
    h = make()
    s = h.session
    now = h.clock()
    assert not s._active(now)
    s._last_tool_end = now  # the model is about to take its next step: watch closely
    assert s._active(now)
    s._busy = 1  # a tool is still running: the model is not replying
    assert not s._active(now)
    s._busy = 0
    h.clock.advance(5.0)
    assert not s._active(h.clock())


def test_a_skill_called_by_its_own_name_counts_as_a_skill_step():
    """Gemini sometimes calls "office:ppt_new" as a function of its own: a failure must still stop a false "done"."""
    from voxling.brain.live import done_claim
    from tests.test_live_session import say_line

    async def fail(args, ctx):
        return SkillResult(False, "PowerPoint did not open.", error="PowerPoint did not open.")

    async def main():
        h = make(skills={"office.ppt_new": FunctionSkill("office.ppt_new", "Create a deck.",
                                                         {"type": "object", "properties": {}}, fail)})
        await h.session.start()
        await say_line(h, "Make a deck about cats")
        h.backend.push(LiveEvent("tool_call", call_id="d1", name="office:ppt_new", args={}))
        await until(lambda: h.backend.result("d1") is not None)
        assert h.backend.result("d1")["skill"] == "office.ppt_new"
        assert h.session._claim_state == done_claim.FAILED
        await h.session.stop()

    run(main())
