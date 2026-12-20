"""The user: "make sure it doesn't say done for anything until it's 99% sure it's done".

On 20 Dec the live screen check answered "yes" twice (16:54:30 and 16:55:19) for a Gmail body that held the English
text and two Arabic copies. Now, for every job, on both paths (live and typed):

1. proof before done: a skill's read-back (``verified``), or a strict screen check that passed;
2. no proof, no plain "done": the model is told to say what it did and what it could not confirm;
3. the screen check is strict (fully and exactly visible: nothing doubled, nothing old left, the right language
   and direction; anything it cannot see is "unsure"), a lukewarm yes from the decision model is not enough, and a
   check with no picture of the window (withheld by the password check, or not taken) never says yes;
4. the check is not blind to long text: the whole text of the box being edited is read through UI Automation's
   Text pattern (the controls table keeps 200 characters), never a password box.

All fakes.
"""
from __future__ import annotations

from tests.test_brain_loop import FakeDecider, make as make_brain, run as run_brain
from tests.test_live_check_vision import picture, started
from tests.test_live_session import call_tool, run
from tests.test_live_tools import TableElements, el
from voxling.brain import prompt as brain_prompt
from voxling.brain.evidence import skill_verdict
from voxling.brain.live import prompt as live_prompt
from voxling.brain.live import tools as tools_mod
from voxling.brain.live.session import proven_change, unverified_change
from voxling.skills.base import FunctionSkill, SkillResult
from voxling.skills.runner import UNCONFIRMED_HINT, _held_to_contract
from voxling.win.capture import SecretsUnknown

ENGLISH = "Dear Ziad, here is the summary of the financial report. " * 3
ARABIC = "إليك ملخص مستند الملخص المالي: يبلغ إجمالي الأصول 2,201,000. " * 3


# --------------------------------------------------------------------------- 1 and 2: proof, or say it


def test_a_change_without_a_read_back_is_marked_unconfirmed_and_never_proves_the_job():
    skill = FunctionSkill("web.mail_draft", "", {}, None)
    held = _held_to_contract(skill, "web.mail_draft", SkillResult(True, "Changed the email.", {}, verified=None))
    assert held.ok and held.data["unconfirmed"] == UNCONFIRMED_HINT and skill_verdict(
        {"ok": True, "status": "done", "data": held.data}) is False
    wrong = _held_to_contract(skill, "web.mail_draft", SkillResult(True, "Changed it.", {}, verified=False))
    assert not wrong.ok and wrong.summary.startswith("Not done: Voxling read it back")
    # act steps (the 20 Dec pastes) prove nothing until a check answers yes.
    steps = ["act: ok. Paste \"ملخص\" into \"Message Body\""]
    assert unverified_change(steps) and not proven_change(steps)
    assert proven_change(steps + ["check: ok. answered yes: the body shows the Arabic text once"])
    assert not proven_change(steps + ["check: ok. answered unsure: the picture was withheld"])


def test_the_prompts_forbid_a_plain_done_without_proof():
    text = open(live_prompt.__file__, encoding="utf-8").read()
    assert 'never a plain "done": say what you did and what you could not confirm' in text
    assert "I replaced the body but couldn't check it" in text
    assert 'never a plain "done"' in brain_prompt._SKILLS


# --------------------------------------------------------------------------- 3: a strict check


def test_the_done_question_asks_for_the_change_fully_and_exactly_for_every_job():
    q = live_prompt.done_question("Sort the second column of the sheet.", "Book1 - Excel")
    assert "fully and exactly visible now" in q and "nothing duplicated" in q
    assert "no old content left beside the new" in q and "in the requested language and direction" in q
    assert "If any part of it cannot be seen or read, answer unsure" in q
    assert "No picture of the window" in live_prompt.CHECK_SYSTEM and "never yes" in live_prompt.CHECK_SYSTEM


def test_the_typed_path_verifies_strictly_too():
    assert "Answer yes unless" not in brain_prompt.VERIFY_SYSTEM
    assert "fully and exactly" in brain_prompt.VERIFY_SYSTEM and "unsure" in brain_prompt.VERIFY_SYSTEM
    assert brain_prompt.parse_verdict("unsure: the body is cut off")[0] is None, "unsure confirms nothing"
    # A lukewarm yes from the decision model (0.75) is not a done: the chat model is asked instead.
    brain, cap, shell, els, inp, ev, planner, checker = make_brain([["click #1", 'done "Finished"']],
                                                                   verify="unsure: cannot see it")
    brain.d.decider = lambda dec=FakeDecider(0.75): dec
    out = run_brain(brain.run("put the summary in the email body", "background"))
    assert checker.calls == 1 and not out.checked and out.unconfirmed, out
    assert "could not confirm" in out.summary, "never a plain done"


def test_a_check_with_the_picture_withheld_never_says_yes():
    class Withheld:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def grab(self, *a, **kw):
            raise SecretsUnknown("The controls of the window in front could not be read.")

    async def main():
        h = await started(["yes: the body shows the summary"])
        h.deps.capture = Withheld(h.cap)
        out = await call_tool(h, "check", question=live_prompt.done_question("Put the summary in the email body."),
                              strict=True)
        assert out["answer"] == "unsure", out
        assert "withheld" in out["why"] and "Do not say it is done" in out["hint"]
        await h.session.stop()

    run(main())


def test_a_strict_check_needs_a_near_certain_yes_from_the_decision_model():
    async def main():
        h = await started(["?"])
        h.deps.make_provider = _no_vision  # the vision model fails: the decision model answers alone
        h.deps.decider = lambda: FakeDecider(0.75)
        loose = await call_tool(h, "check", call_id="c1", question="Is the Email field filled in?")
        strict = await call_tool(h, "check", call_id="c2", question="Is the request done?", strict=True)
        assert loose["answer"] == "yes" and strict["answer"] == "unsure", (loose, strict)
        await h.session.stop()

    run(main())


async def _fails(*_a, **_kw):
    raise RuntimeError("the check model did not answer")


def _no_vision(spec):
    raise RuntimeError("the check model did not answer")


def test_the_live_done_check_is_strict():
    text = open(tools_mod.__file__.replace("tools.py", "session.py"), encoding="utf-8").read()
    assert '"compare": True, "strict": True' in text
    assert tools_mod.DONE_YES_AT >= 0.97


# --------------------------------------------------------------------------- 4: never blind to long text


class EditorElements(TableElements):
    """A Gmail body whose table value is cut at 200 characters, and its whole text through the Text pattern."""

    def __init__(self, rows, texts):
        super().__init__(rows)
        self.texts = texts
        self.read: list[str] = []

    def full_text(self, element, limit=20000):
        self.read.append(element.name)
        return self.texts.get(element.name)


def test_check_reads_the_whole_text_of_the_box_being_edited():
    body = f"{ENGLISH}\n{ARABIC}\n{ARABIC}"
    rows = [el(1, "field", "Subject", value="Financial summary", rect=(200, 100, 400, 24)),
            el(2, "field", "Message Body", value=body[:199] + "…", focused=True, rect=(200, 140, 500, 300)),
            el(3, "field", "Password", rect=(200, 460, 200, 24), secure=True)]
    elements = EditorElements(rows, {"Message Body": body, "Password": "hunter2"})

    async def main():
        h = await started(["no: the Arabic summary is there twice"], elements=elements, img=picture((255, 255, 255)))
        out = await call_tool(h, "check", question=live_prompt.done_question("Put the summary in Arabic in the email."),
                              strict=True)
        assert out["answer"] == "no" and "editor text" in out["seen"], out
        _system, user = h.provider.messages[0]
        assert user.text.count(ARABIC.strip()[:40]) >= 2, "the second copy, past 200 characters, is in STATE"
        assert 'The whole text of the box "Message Body"' in user.text
        assert "hunter2" not in user.text and elements.read == ["Message Body"], "never a password box"
        await h.session.stop()

    run(main())


def test_without_a_focused_box_a_web_email_body_is_read():
    rows = [el(2, "field", "Message Body", value="Hi", rect=(200, 140, 500, 300))]
    elements = EditorElements(rows, {"Message Body": "Hi Sam,\nthe whole body."})

    async def main():
        h = await started(["yes: fine"], elements=elements)
        out = await call_tool(h, "check", question="Is the body right?")
        assert "editor text" in out["seen"] and elements.read == ["Message Body"]
        await h.session.stop()

    run(main())
