"""One yes for one action, leaving a wrong state, and steps planned together: the screen worker on a made-up calendar.

22 Dec 2026: one deletion on the screen was asked about four times (the screen model, the safety gate, and both again
for the app's dialog), and a second click on the event opened its name for editing. Fakes only: no model, no input.
"""
from __future__ import annotations

import asyncio
import io
import re
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from voxling.brain import screen_worker as sw
from voxling.brain.computer_use import GEMINI_MODEL, Action, GeminiComputerUse, Picture, make_client
from voxling.core import consent
from voxling.core.config import Settings
from voxling.core.consent import Consent
from voxling.core.safety import label_risk
from voxling.core.types import ActionResult, Element, ElementTable, Frame

from tests.test_screen_worker import WIN, Elements, Keys, Screen, make, run

EVENT = "dummy event, 10:00 PM to 10:30 PM"
OTHER = "Budget review, 6:00 PM to 7:00 PM"


def b(role, name):
    return Element(0, role, name)


# =========================================================================== the rule itself


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def deleting(thing=EVENT, kind="delete", question="Delete?"):
    """The user has just said yes to pressing Delete for ``thing``."""
    c = Consent(clock=Clock(), job="delete the dummy event")
    c.begin()
    c.picked(thing)
    c.begin()
    assert not c.covers(kind, "Delete")
    c.give(kind, question)
    return c


def pressed(c, before, after, changed=True):
    c.looked([b(*x) for x in before], [b(*x) for x in after], changed=changed)
    c.begin()


CALENDAR = [("button", EVENT), ("button", OTHER), ("button", "Delete")]
DIALOG = [*CALENDAR, ("button", "Delete event?"), ("button", "Don't delete"), ("button", "Yes")]


def test_the_models_question_and_the_gates_are_one():
    c = deleting()
    assert c.covers("delete", "Delete")  # the gate, for the very same step


def test_the_apps_own_dialog_is_covered_and_nothing_after_it():
    c = deleting()
    pressed(c, CALENDAR, DIALOG)
    assert c.covers("delete", "Yes")
    pressed(c, DIALOG, [("button", OTHER), ("button", "Delete")])  # gone: the app selects the next event itself
    assert not c.covers("delete", "Delete")


def test_a_look_that_reads_no_controls_does_not_say_that_it_is_gone():
    c = deleting()
    pressed(c, CALENDAR, [])
    assert not c.yes.gone and not c.finished()
    c = deleting()
    c.looked([b(*x) for x in CALENDAR], [b("button", OTHER)], changed=True)
    assert c.yes.gone and c.finished()


def test_a_retry_of_the_same_deletion_is_covered_and_another_event_is_not():
    c = deleting()
    pressed(c, CALENDAR, CALENDAR, changed=False)
    c.picked(EVENT)
    assert c.covers("delete", "Delete")
    pressed(c, CALENDAR, CALENDAR, changed=False)
    c.picked(OTHER)
    c.begin()
    assert not c.covers("delete", "Delete")


@pytest.mark.parametrize("kind", ["send", "pay", "credentials", "system"])
def test_another_kind_of_step_asks_again(kind):
    c = deleting()
    assert not c.covers(kind, "Delete")
    pressed(c, CALENDAR, DIALOG)
    assert not c.covers(kind, "Yes")


def test_a_plain_yes_of_the_apps_dialog_is_covered_unless_it_would_tell_others():
    c = deleting()
    pressed(c, CALENDAR, DIALOG)
    assert c.covers("other", "Yes")  # its button names no risk, and nothing in the dialog names another one
    c = deleting()
    pressed(c, CALENDAR, [*DIALOG, ("button", "Send cancellation")])
    assert not c.covers("other", "Yes") and not c.covers("send", "Send cancellation")
    c = deleting()
    assert not c.covers("other", "Save changes")


def test_a_yes_ends_with_time_and_use():
    c = deleting()
    pressed(c, CALENDAR, CALENDAR, changed=False)
    c.clock.now += consent.YES_S + 1
    assert not c.covers("delete", "Delete") and c.yes is None
    c = deleting()
    for _ in range(consent.MAX_USES):
        pressed(c, CALENDAR, CALENDAR, changed=False)
        assert c.covers("delete", "Delete")
    pressed(c, CALENDAR, CALENDAR, changed=False)
    assert not c.covers("delete", "Delete")


def test_a_message_is_never_sent_twice_on_one_yes():
    chat = [("field", "Message"), ("button", "Send")]
    c = deleting("Sam", "send")
    pressed(c, chat, [("field", "Message"), ("button", "Send"), ("text", "hello")])
    assert not c.covers("send", "Send")
    c = deleting("Sam", "send")
    pressed(c, chat, chat, changed=False)  # the first press did nothing at all
    assert c.covers("send", "Send")


def test_a_payment_dialog_with_an_amount_the_question_did_not_name_asks():
    shop = [("button", "Pay now")]
    for total, fine in (("$12.00", True), ("$49.00", False)):
        c = deleting("Basket", "pay", "Pay $12.00 to the shop?")
        dialog = [*shop, ("text", f"Total {total}"), ("button", "Confirm")]
        pressed(c, shop, dialog)
        assert c.covers("pay", "Confirm", around=f"Total {total} Confirm") is fine


def test_ask_first_for_the_app_asks_every_step():
    c = deleting()
    assert c.covers("delete", "Delete", strict=True)  # the same step is one question all the same
    pressed(c, CALENDAR, DIALOG)
    assert not c.covers("delete", "Yes", strict=True)


def test_a_thing_that_cannot_be_told_is_never_taken_for_the_same_one():
    c = deleting("")
    pressed(c, CALENDAR, CALENDAR, changed=False)
    c.picked("")
    assert not c.covers("delete", "Delete")


def test_the_calendar_skills_yes_goes_to_the_job_that_names_the_event_only():
    consent.hand_over("delete", "dummy event", "22:00")
    assert consent.take("Delete the budget review") is None
    consent.hand_over("delete", "dummy event", "22:00")
    yes = consent.take("Delete the event dummy event on Tuesday at 22:00")
    c = Consent(job="x", yes=yes)
    c.begin()
    c.picked("dummy event, 6:00 PM to 6:30 PM")  # the same name at another time
    assert not c.covers("delete", "Delete")
    c.picked(EVENT)
    assert c.covers("delete", "Delete")
    assert consent.take("Delete the event dummy event on Tuesday at 22:00") is None  # once


@pytest.mark.parametrize("name,role,command", [
    ("Delete", "button", True), ("Delete event", "button", True), ("More options", "button", True),
    ("Verwijderen", "button", True), ("حذف الحدث", "button", True), ("Open", "menuitem", True),
    ("Delete me later, 10:00 PM", "button", False), (EVENT, "button", False), (EVENT, "checkbox", False),
])
def test_what_is_a_command_and_what_is_a_thing(name, role, command):
    assert consent.is_command(name, role) is command


@pytest.mark.parametrize("caption", ["Cancel meeting", "Send cancellation", "Vergadering annuleren", "Annuler la réunion",
                                     "Cancelar reunión", "إلغاء الاجتماع"])
def test_cancelling_a_meeting_counts_as_sending(caption):
    assert label_risk(caption) == "send"


@pytest.mark.parametrize("caption", ["Cancel", "Annuleren", "إلغاء", "Close"])
def test_a_plain_cancel_does_not(caption):
    assert not label_risk(caption)


# =========================================================================== the worker on a made-up calendar


class Page(Screen):
    """A picture that changes with ``state``."""

    state = 0

    def grab(self, display=None, *, max_edge=1280, quality=70):
        self.seq += 1
        img = Image.new("RGB", (800, 600), "white")
        ImageDraw.Draw(img).rectangle((110 + self.state % 9 * 40, 80, 140 + self.state % 9 * 40, 140), fill="blue")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality)
        return Frame(jpeg=buf.getvalue(), width=800, height=600, region=(0, 0, 800, 600), display_id=1, seq=self.seq)


class App(Elements):
    """A day with two events, Delete, the app's dialog, and a name that opens for editing on a second click."""

    def __init__(self, page, *, dialog=True, stubborn=0):
        super().__init__()
        self.page, self.dialog, self.stubborn = page, dialog, stubborn
        self.events = [OTHER, EVENT]
        self.selected = ""
        self.asking = self.renaming = False
        self.typed: list[str] = []
        self.deleted: list[str] = []

    def table(self):
        els = [Element(0, "button", name, rect=(20, 100 + 60 * i, 200, 40)) for i, name in enumerate(self.events)]
        els.append(Element(0, "button", "Delete", rect=(300, 20, 60, 30)))
        els.append(Element(0, "button", "Send", rect=(300, 60, 60, 30)))
        if self.asking:
            els += [Element(0, "text", "Delete event?", rect=(180, 215, 200, 20)),
                    Element(0, "button", "Yes", rect=(200, 240, 60, 30)),
                    Element(0, "button", "Don't delete", rect=(280, 240, 90, 30))]
        for n, e in enumerate(els, 1):
            e.n, e.screen_rect = n, e.rect
        return els

    def snapshot(self, frame, hwnd=None, *, limit=160):
        self.els = self.table()
        return ElementTable(elements=self.els, window=WIN, frame_seq=frame.seq)

    def focused_element(self, frame, hwnd=None):
        if not self.renaming:
            return None
        y = 100 + 60 * self.events.index(self.selected)
        return Element(0, "field", "", self.selected.split(",")[0], focused=True, rect=(30, y + 5, 180, 30))

    def act(self, element, action, text=""):
        self.acts.append((element.name, action, text))
        self.click(element.name)
        return ActionResult(True, via="uia-" + action)

    def click(self, name):
        self.page.state += 1
        if name in self.events:
            self.renaming = self.selected == name
            self.selected = name
        elif name == "Delete" and self.selected:
            if self.stubborn:
                self.stubborn -= 1
                self.page.state -= 1
            elif self.dialog:
                self.asking = True
            else:
                self.gone()
        elif name == "Yes" and self.asking:
            self.gone()
        elif name == "Don't delete":
            self.asking = False

    def gone(self):
        self.asking = False
        self.deleted.append(self.selected)
        self.events.remove(self.selected)
        self.selected = ""


def job(turns, *, answer=True, words="Delete the dummy event today at 10 pm", keyboard=None, **kw):
    w, inp, events, _els, client, _checks = make([], answer=answer)
    page = Page()
    app = App(page, **kw)
    for part in (w, w.executor):
        part.capture = page
        part.elements = app
    if hasattr(w, "hand"):
        for name in ("capture", "elements"):
            if hasattr(w.hand, name):
                setattr(w.hand, name, page if name == "capture" else app)
    post = inp.post

    def typed(evs):
        post(evs)
        for e in evs:
            if e.kind == "key_down" and app.renaming:
                if e.key == "escape":
                    app.renaming = False
                    page.state += 1
                else:
                    app.typed.append(e.key)

    inp.post = typed
    client.turns = list(turns)
    listed = client.next

    async def named(text, pictures):
        """The script names controls as "@Delete"; the ids are the ones of this turn's list."""
        turn = await listed(text, pictures)
        for a in turn.actions:
            wanted = str(a.args.get("id") or "")
            if wanted.startswith("@"):
                found = re.search(rf'(?m)^\W*(c\d+)\b[^\n"]*"{re.escape(wanted[1:])}', text)
                assert found, f"{wanted} is not in the list"
                a.args["id"] = found[1]
        return turn

    client.next = named
    return w, app, events, client


def press(name, confirm=""):
    return Action("control", {"id": f"@{name}", "action": "invoke"}, intent=f"Press {name}", confirm=confirm)


def yes():
    return Action("control", {"id": "@Yes", "action": "invoke"}, intent="Confirm deleting it", confirm="Deletes it.")


DONE = Action("finish", {"success": True, "summary": "Deleted."})


def test_one_deletion_with_the_models_and_the_apps_own_questions_is_asked_about_once():
    w, app, events, _ = job([[press(EVENT)], [press("Delete", confirm="This deletes the event.")], [yes()], [DONE]])
    out = run(w.run("Delete the dummy event today at 10 pm"))
    assert out.state == "done" and app.deleted == [EVENT]
    assert [str(c["title"]) for c in events.confirms] == [f'Delete "{EVENT}"']


def test_two_events_are_two_questions():
    two = [[press(EVENT)], [press("Delete", confirm="Deletes.")], [yes()],
           [press(OTHER)], [press("Delete", confirm="Deletes.")], [yes()], [DONE]]
    w, app, events, _ = job(two)
    run(w.run("Delete the dummy event and the budget review"))
    assert app.deleted == [EVENT, OTHER]
    assert [str(c["title"]) for c in events.confirms] == [f'Delete "{EVENT}"', f'Delete "{OTHER}"']


def test_the_wrong_event_is_named_in_the_question_and_a_no_ends_it():
    w, app, events, _ = job([[press(OTHER)], [press("Delete", confirm="Deletes.")]], answer=False)
    out = run(w.run("Delete the dummy event today at 10 pm"))
    assert out.state == "declined" and not app.deleted and OTHER in str(events.confirms[0]["title"])


def test_a_retry_that_did_nothing_is_not_asked_about_again():
    w, app, events, _ = job([[press(EVENT)], [press("Delete", confirm="D.")], [press("Delete", confirm="D.")], [yes()],
                             [DONE]], stubborn=1)
    assert run(w.run("Delete the dummy event")).state == "done"
    assert app.deleted == [EVENT] and len(events.confirms) == 1


def test_a_deletion_that_the_model_says_tells_others_is_asked_about():
    w, app, events, _ = job([[press(EVENT)], [press("Delete", confirm="D.")],
                             [Action("control", {"id": "@Yes", "action": "invoke"}, intent="Confirm deleting it",
                                     confirm="Send cancellation to 3 people.")], [DONE]])
    run(w.run("Delete the dummy event"))
    assert app.deleted == [EVENT] and len(events.confirms) == 2
    assert "Send cancellation" in str(events.confirms[1]["detail"])


def test_sending_after_a_deletion_is_its_own_question():
    w, app, events, _ = job([[press(EVENT)], [press("Delete", confirm="D.")], [yes()],
                             [press("Send", confirm="Sends it.")],
                             [DONE]])
    run(w.run("Delete the dummy event and send the mail"))
    assert app.deleted == [EVENT] and len(events.confirms) == 2


def test_a_name_opened_by_accident_is_left_with_escape_and_nothing_is_typed():
    w, app, events, client = job([[press(EVENT)], [press(EVENT), Action("type", {"text": "x"})], [DONE]])
    run(w.run("Delete the dummy event"))
    assert not app.renaming and app.events == [OTHER, EVENT] and not app.typed
    assert "Voxling pressed Escape and nothing was changed" in client.seen[2][0]
    assert "Do not click it again" in client.seen[2][0]


def test_a_rename_that_was_asked_for_stays_open():
    w, app, _events, client = job([[press(EVENT)], [press(EVENT)], [DONE]])
    run(w.run("Rename the dummy event to lunch"))
    assert app.renaming and "pressed Escape" not in client.seen[2][0] and "The keyboard types into" in client.seen[2][0]


def test_nothing_goes_into_a_box_that_would_not_close():
    w, app, _events, client = job([[press(EVENT)], [press(EVENT)], [Action("type", {"text": "x"})],
                                   [Action("press_key", {"key": "Delete"})], [DONE]])
    w.executor.input.post = lambda evs: None  # Escape does not close it
    run(w.run("Delete the dummy event"))
    assert "press Escape first" in client.seen[2][0]
    assert client.seen[4][0].count("opened by accident, and typing there would rename") == 2


def test_several_steps_in_one_reply_and_the_check_with_the_last_one():
    w, app, events, client = job([[press(EVENT), press("Delete", confirm="Deletes.")], [yes(), DONE]])
    out = run(w.run("Delete the dummy event"))
    assert out.state == "done" and out.turns == 2 and app.deleted == [EVENT] and len(events.confirms) == 1
    assert out.summary == "looks right"  # what the check saw, not what was said before the step ran


def test_a_deletion_that_went_through_is_checked_without_another_reply():
    w, app, _events, client = job([[press(EVENT)], [press("Delete", confirm="D.")], [yes()], [DONE]])
    out = run(w.run("Delete the dummy event"))
    assert out.state == "done" and out.checked == "yes" and out.turns == 3 and len(client.seen) == 3
    w, app, _events, client = job([[press(EVENT)], [press("Delete", confirm="D.")], [yes()], [DONE]])
    answers = [("no", "the calendar is not back"), ("yes", "all of it")]

    async def checker(*_a):
        return answers.pop(0)

    w.checker = checker
    out = run(w.run("Delete the dummy event"))
    assert out.turns == 4 and "not all done yet: the calendar is not back" in client.seen[3][0]


def test_the_rest_of_a_reply_is_not_done_on_a_dialog_that_came_up():
    click = Action("click", {"x": 200, "y": 120}, intent="Click the other event")
    w, app, _events, client = job([[press(EVENT)], [press("Delete", confirm="D."), click], [DONE]])
    run(w.run("Delete the dummy event"))
    assert app.asking and app.selected == EVENT
    assert "the rest of that reply was not done" in client.seen[2][0]


def test_what_a_step_brought_up_is_told_and_listed_first():
    w, app, _events, client = job([[press(EVENT)], [press("Delete", confirm="D.")], [DONE]])
    run(w.run("Delete the dummy event"))
    text = client.seen[2][0]
    assert 'New on it: button "Don\'t delete"' in text or 'New on it: button "Yes"' in text


def test_time_spent_waiting_for_the_user_is_not_the_jobs():
    w, app, events, _ = job([[press(EVENT)], [press("Delete", confirm="D.")], [yes()], [DONE]])
    now = [0.0]
    w.clock = lambda: now[0]

    async def slow(request):
        events.confirms.append(request)
        now[0] += w.max_seconds + 50
        w.executor.waited += w.max_seconds + 50
        return True

    events.confirm = slow
    assert run(w.run("Delete the dummy event")).state == "done"


# =========================================================================== continue really continues


class Keeper:
    """The user's touch paused Voxling; "continue" comes after a moment, and they moved something meanwhile."""

    def __init__(self, app, times=1):
        self.app, self.left, self.waits = app, times, 0

    @property
    def paused(self):
        return self.left > 0

    async def wait_ready(self, should_stop):
        self.waits += 1
        self.left -= 1
        self.app.page.state += 1
        return "ready"


def test_after_continue_the_job_looks_again_and_goes_on(monkeypatch):
    w, app, events, client = job([[press(EVENT)], [press(EVENT)], [press("Delete", confirm="D.")], [yes()], [DONE]])
    keeper = Keeper(app)
    monkeypatch.setattr(sw, "keeper_of", lambda _inp: keeper)
    import voxling.brain.executor as ex

    monkeypatch.setattr(ex, "keeper_of", lambda _inp: keeper, raising=False)
    out = run(w.run("Delete the dummy event"))
    assert out.state == "done" and keeper.waits == 1 and app.deleted == [EVENT] and len(events.confirms) == 1
    first, second = client.seen[0][1][0], client.seen[1][1][0]
    assert first.png != second.png and sw.LOOK_AGAIN in client.seen[1][0]  # a new picture, and told why


# =========================================================================== the controls list


def test_the_controls_the_job_names_come_before_a_months_worth_of_days():
    w, *_ = make([])
    days = [Element(0, "button", f"{i} December", rect=(5 + i % 7 * 30, 5 + i // 7 * 30, 28, 28)) for i in range(1, 60)]
    wanted = [Element(0, "button", "Budget review, 6:00 PM", rect=(230, 100, 150, 40)),
              Element(0, "button", "More options", rect=(350, 200, 40, 40))]
    table = [*days, *wanted]
    for n, e in enumerate(table, 1):
        e.n, e.screen_rect = n, e.rect
    w._job_words = frozenset({"budget", "review"})
    img = Image.new("RGB", (800, 600))
    frame = Page().grab()
    lines, ids = w.controls(sw.Shot(frame=frame, table=ElementTable(elements=table, window=WIN, frame_seq=1),
                                    window=WIN, image=img, png=b""))
    text = str(lines)
    assert "Budget review" in text and "More options" in text and text.index("Budget review") < text.index("December")


# =========================================================================== the screen model


def test_the_screen_model_does_not_follow_the_planning_model():
    s = Settings()
    s.provider = "gemini:gemini-4-neon"
    assert make_client(s, Keys(gemini="g")).model == GEMINI_MODEL == "gemini-4-hydrogen"
    s.worker_model = "gemini:gemini-4-neon"  # the user's own choice for screen jobs
    assert make_client(s, Keys(gemini="g")).model == "gemini-4-neon"


def test_little_thinking_is_asked_for_and_dropped_when_the_model_refuses_it():
    import httpx

    sent = []

    def answer(request):
        import json

        body = json.loads(request.content)
        sent.append(body)
        if "generation_config" in body:
            return httpx.Response(400, json={"error": {"message": "thinking_level is not supported"}})
        return httpx.Response(200, json={"status": "completed", "steps": [
            {"type": "function_call", "name": "finish", "arguments": {"success": True, "summary": "ok"}}]})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            g = GeminiComputerUse("k", "gemini-4-hydrogen", client=http)
            await g.next("x", [Picture(b"\x89PNG", 10, 10)])
            await g.next("x", [Picture(b"\x89PNG", 10, 10)])

    run(go())
    assert sent[0]["generation_config"]["thinking_level"] == "low"
    assert ["generation_config" in s for s in sent] == [True, False, False]  # refused once, never sent again


def test_a_big_picture_goes_as_jpeg_and_a_plain_one_as_it_is():
    import random

    from voxling.brain.computer_use import _light

    rnd = random.Random(1)
    noisy = Image.new("RGB", (300, 200))
    noisy.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(300 * 200)])
    for img, kind in ((noisy, "image/jpeg"), (Image.new("RGB", (900, 600), "white"), "image/png")):
        buf = io.BytesIO()
        img.save(buf, "PNG")
        assert _light(buf.getvalue())[1] == kind
    assert _light(b"x" * 100_000) == (b"x" * 100_000, "image/png")


# =========================================================================== what the live model is told


def test_the_live_model_gets_one_fixed_line_to_say_once():
    from voxling.brain.live.tools import ASK_NOW, _screen_question

    line = _screen_question(SimpleNamespace(what=f'Delete "{EVENT}"', why="This deletes it."))
    assert "Say exactly this one question" in line and "Never ask it again" in line and "dummy event" in line
    assert "never say the question again" in ASK_NOW
