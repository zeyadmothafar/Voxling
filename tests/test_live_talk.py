"""Talk while working: "A little" (the plan, milestones, the result) or "A lot" (every step aloud).

Speed audit Q5: narrating every step made the live model end its turn after speaking (early stops in
41% of turns). The default now says the plan once, works quietly and says the result; the step line
above the orb still shows every step, from the tool calls. All fakes: no window, model or microphone.
"""
from __future__ import annotations

import asyncio
import json

from voxling.brain.live.base import LiveEvent
from voxling.brain.live.fake import FakeLiveBackend
from voxling.brain.live.prompt import TALK_CHOICES, system_instruction, talk_rule
from voxling.core.config import CHOICES, Settings, load_settings, save_settings
from tests.test_live_session import _AnnouncedDecider, _reminders, call_tool, make, run, say_line, until
from tests.test_ui_shell import Spy, app, ctx, english, home, keep, pump  # noqa: F401 - fixtures

LOT = "Narrate each meaningful step aloud"


# --------------------------------------------------------------------------- the setting


def test_a_little_is_the_default_setting():
    assert Settings().live_talk == "little"
    assert CHOICES["live_talk"] == ("little", "lot") == TALK_CHOICES


def test_the_setting_is_saved_and_an_unknown_value_falls_back_to_a_little(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings()
    s.live_talk = "lot"
    save_settings(s, path)
    assert json.loads(path.read_text(encoding="utf-8"))["live_talk"] == "lot"
    assert load_settings(path).live_talk == "lot"
    path.write_text(json.dumps({"live_talk": "nonstop"}), encoding="utf-8")
    assert load_settings(path).live_talk == "little"


# --------------------------------------------------------------------------- the prompt for each setting


def test_a_little_says_the_plan_once_works_quietly_and_speaks_with_the_next_call():
    text = system_instruction("background")  # the default
    assert text == system_instruction("background", talk="little")
    assert LOT not in text
    rule = talk_rule("little")
    assert rule in text
    assert "plan in one short sentence" in rule and "I'll find the file, open it and draft the email" in rule
    assert "same reply as" in rule, "a spoken line goes with the next tool call, not in a reply of its own"
    assert "Then work quietly" in rule
    for milestone in ("takes a while", "goes wrong", "plan changes", "answer or approval"):
        assert milestone in rule, milestone
    assert "beside the orb" in rule, "the model knows the user sees every step on the screen"
    # The end of the job and the next-step offer are unchanged.
    assert "Finish by saying what you verified and what remains" in text and "Be proactive" in text
    assert "Respect requests to work quietly" in text
    assert "in the user's language" in rule


def test_a_lot_keeps_todays_narration_of_each_step():
    text = system_instruction("background", talk="lot")
    assert talk_rule("lot") in text
    assert "acknowledge the user's goal aloud" in text and "Never restart the sentence" in text
    assert LOT in text and "Then work quietly" not in text
    assert "Finish by saying what you verified and what remains" in text


def test_an_unknown_talk_value_is_a_little():
    assert talk_rule("") == talk_rule("chatty") == talk_rule("little")
    assert system_instruction("guide", talk="chatty") == system_instruction("guide")


def test_the_arabic_and_dialect_rules_are_the_same_for_both_settings():
    little = system_instruction("background", "ar", dialect="gulf")
    lot = system_instruction("background", "ar", dialect="gulf", talk="lot")
    assert "Gulf Arabic" in little and "Gulf Arabic" in lot
    assert little.replace(talk_rule("little"), "") == lot.replace(talk_rule("lot"), "")


# --------------------------------------------------------------------------- applied at the next conversation start


def test_the_setting_reaches_the_conversation_at_its_next_start():
    async def main():
        h = make()
        await h.session.start()
        assert talk_rule("little") in h.backend.system and LOT not in h.backend.system
        h.s.live_talk = "lot"  # changed in Settings while the conversation is open
        assert talk_rule("little") in h.backend.system, "the open conversation keeps its instruction"
        await h.session.stop()
        await h.session.start()
        assert talk_rule("lot") in h.backend.system
        await h.session.stop()

    run(main())


def test_a_lot_from_settings_narrates():
    async def main():
        h = make(live_talk="lot")
        await h.session.start()
        assert LOT in h.backend.system
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the step line above the orb


def test_every_step_still_shows_above_the_orb_when_the_model_says_nothing():
    """The step line comes from the tool calls themselves, not from what the model says."""
    async def main():
        h = make()
        await h.session.start()
        await say_line(h, "Check the form and fill in my name")
        assert "elements" in await call_tool(h, "look", "t1")
        assert (await call_tool(h, "find", "t2", target="Name field"))
        assert (await call_tool(h, "check", "t3", question="Is the form open?")) is not None
        labels = [label for state, label in h.ev.states if state == "acting"]
        assert "Reading the screen" in labels
        assert any(label.startswith("Looking for") and "Name field" in label for label in labels)
        assert "Checking the screen" in labels
        assert not [c for c in h.ev.captions if c[0] == "voxling"], "the model said nothing at all"
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- the request check stays consistent


def test_a_quiet_model_is_not_reminded_during_a_long_tool_but_is_when_it_really_stops():
    """A typed request (the Ask panel during a conversation) follows the same rule as a spoken one."""
    from voxling.brain.live.session import NUDGE_TEXT, STALL_S

    async def main():
        h = make()
        judge = _AnnouncedDecider(0.9)  # "unfinished", whenever it is asked
        h.deps.decider = lambda: judge
        h.session.nudge_s = 0.05
        release = asyncio.Event()
        real_call = h.session.tools.call

        async def long_call(name, args):
            if name == "look":
                await release.wait()  # making pictures, starting Excel: many seconds
                return {"ok": True, "summary": "Five pictures made."}
            return await real_call(name, args)

        h.session.tools.call = long_call
        await h.session.start()
        h.session.send_text("Make five pictures of cats and put them in a deck")
        await until(lambda: h.session._job_request)
        h.backend.push(LiveEvent("transcript_out", text="I'll make the pictures, then build the deck."))
        h.backend.push(FakeLiveBackend.tool_call("t1", "look"))
        await until(lambda: h.session._busy)
        for _ in range(4):  # 40 s with no words while the tool works
            h.clock.advance(STALL_S + 2)
            await h.session.tick()
            await asyncio.sleep(0.02)
        assert not judge.asked and not _reminders(h) and NUDGE_TEXT not in h.backend.texts
        assert h.session.running and not [n for n in h.ev.notices if n[0] == "warn"]
        release.set()
        await until(lambda: h.backend.result("t1") is not None)
        h.backend.push(LiveEvent("turn_complete"))  # the model stops quietly with the deck not made
        await until(lambda: _reminders(h), timeout=2.0)
        assert judge.asked and "- look: ok" in judge.asked[-1]
        assert "Make five pictures of cats" in _reminders(h)[0]
        await h.session.stop()

    run(main())


def test_a_quiet_model_that_stops_after_its_plan_or_after_a_result_is_still_reminded():
    """The plan sentence, then nothing (no tool, no turn end): the stall check runs after STALL_S, as before.
    A tool result with no answer at all: the result watchdog reminds it, as before."""
    from voxling.brain.live.session import NUDGE_TEXT, STALL_S

    async def main():
        h = make()
        judge = _AnnouncedDecider(0.9)
        h.deps.decider = lambda: judge
        await h.session.start()
        await say_line(h, "Open the report and email a summary")
        h.backend.push(LiveEvent("transcript_out", text="I'll open the report, then draft the email."))
        await until(lambda: "open the report" in h.session._out_line)
        h.clock.advance(STALL_S - 1)
        await h.session.tick()
        await asyncio.sleep(0.05)
        assert not judge.asked, "not quiet long enough yet"
        h.clock.advance(2)
        await h.session.tick()
        await until(lambda: _reminders(h), timeout=2.0)
        assert "did not call the tool" in _reminders(h)[0]

        h.session.nudge_s = 0.05
        h.backend.push(FakeLiveBackend.tool_call("t1", "look"))  # it carries on quietly, then goes silent
        await until(lambda: h.backend.result("t1") is not None)
        await until(lambda: any(t.startswith(NUDGE_TEXT) for t in h.backend.texts), timeout=2.0)
        await h.session.stop()

    run(main())


# --------------------------------------------------------------------------- Settings > Conversation


def test_settings_offer_talk_while_working_next_to_the_conversation_options(app, ctx, keep):
    from voxling.ui.settings import TALK_HELP, SettingsWindow

    win = SettingsWindow(ctx)
    keep(win)
    s = ctx.settings
    saved = Spy(ctx.bridge.settingsSaved)
    assert win.live_talk_row.title_label.text() == "Talk while working"
    assert win.live_talk._options == [("little", "A little"), ("lot", "A lot")]
    assert win.live_talk.value() == "little"
    assert win.live_talk_row.description_label.text() == TALK_HELP["little"]
    win.live_talk.set_value("lot", emit=True)
    assert s.live_talk == "lot" and len(saved) == 1
    assert win.live_talk_row.description_label.text() == TALK_HELP["lot"]
    s.live_talk = "little"
    before = len(saved)
    ctx.bridge.settingsChanged.emit()
    assert len(saved) == before, "re-reading does not save"
    assert win.live_talk.value() == "little"
    assert set(TALK_HELP) == set(CHOICES["live_talk"])
