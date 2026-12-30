"""The quick step of a screen job (``brain/fast_press``): the decision model names the next press, when it is sure.

Fakes only: a made-up window, a decision model that answers from a script, no real model and no real input.
"""
from __future__ import annotations

import asyncio
import json
import re

import httpx
import pytest

from voxling.brain import fast_press as fp
from voxling.brain import screen_worker as sw
from voxling.brain.computer_use import CONTROL, Action
from voxling.brain.decide import Answer, GoogleDecisions
from voxling.brain.screen_worker import QUICK, ScreenWorker
from voxling.core import private, spending
from voxling.core.types import ActionResult, Element, ElementTable, ProviderError

from tests.test_one_yes import Page
from tests.test_screen_worker import WIN, Elements, make, run

DONE = Action("finish", {"success": True, "summary": "Done, said the screen model."})


class App(Elements):
    """A settings window: pages on the left, a switch and Apply on the notifications page, Delete with its question."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.open = "General"
        self.on = False
        self.applied = False
        self.asking = False
        self.deleted = False
        self.stuck = False  # nothing that is pressed does anything
        self.dead: set[str] = set()  # these do nothing
        self.pressed: list[str] = []
        self.also: list[Element] = []

    def table(self):
        els = [Element(0, "tab", name, "selected" if name == self.open else "", rect=(10, 60 + 50 * i, 150, 40),
                       actions=("select",)) for i, name in enumerate(("General", "Notifications", "Storage"))]
        if self.open == "Notifications":
            els.append(Element(0, "checkbox", "Message previews", "checked" if self.on else "unchecked",
                               rect=(200, 80, 160, 30), actions=("toggle",)))
        if self.open == "Storage" and not self.deleted:
            els.append(Element(0, "button", "Delete old backups", rect=(200, 80, 160, 30), actions=("invoke",)))
        if self.asking:
            els += [Element(0, "text", "Delete old backups?", rect=(200, 160, 160, 20)),
                    Element(0, "button", "Yes", rect=(200, 200, 60, 30), actions=("invoke",)),
                    Element(0, "button", "No", rect=(280, 200, 60, 30), actions=("invoke",))]
        els += [Element(0, "button", "Apply", rect=(300, 260, 70, 30), actions=("invoke",)),
                Element(0, "field", "Search", rect=(200, 20, 120, 25), actions=("set_value",))]
        els += [Element(0, e.role, e.name, e.value, rect=e.rect, actions=e.actions, secure=e.secure, enabled=e.enabled)
                for e in self.also]
        for n, e in enumerate(els, 1):
            e.n, e.screen_rect = n, e.rect
        return els

    def snapshot(self, frame, hwnd=None, *, limit=160):
        self.els = self.table()
        return ElementTable(elements=self.els, window=WIN, frame_seq=frame.seq)

    def act(self, element, action, text=""):
        name = element.name
        self.pressed.append(name)
        if self.stuck or name in self.dead:
            return ActionResult(True, via="uia-" + action)
        self.page.state += 1
        if name in ("General", "Notifications", "Storage"):
            self.open = name
        elif name == "Message previews":
            self.on = not self.on
        elif name == "Apply":
            self.applied = True
        elif name == "Delete old backups":
            self.asking = True
        elif name == "Yes":
            self.asking, self.deleted = False, True
        elif name == "No":
            self.asking = False
        return ActionResult(True, via="uia-" + action)


class Decisions:
    """A decision model from a script. A step is ``(the control's name or "other", how sure)``, ``"done"``, an error to
    raise, or a number of seconds to say nothing for. After the script it knows nothing."""

    name, model, last_ms = "google", "gemini-decision-2", 1.0

    def __init__(self, *script, told=0.02, finished=0.99):
        self.script, self.told, self.finished = list(script), told, finished
        self.seen: list[tuple[str, dict]] = []  # what it was asked: the text, the options
        self.checks = 0

    async def ask(self, jpeg, context, questions):
        by = {q.key: q for q in questions}
        if "next" not in by:
            self.checks += 1
            return {q.key: Answer("yes_no", yes=self.finished, confidence=self.finished) for q in questions}
        options = by["next"].options
        self.seen.append((context, options))
        step = self.script.pop(0) if self.script else ("other", 0.4)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, (int, float)):
            await asyncio.sleep(step)
            step = ("other", 0.99)
        done = 0.02
        if step == "done":
            step, done = ("other", 0.97), 0.98
        name, sure = step
        key = name if name == "other" else next(k for k, v in options.items() if f'"{name}"' in v)
        return {"next": Answer("choice", choice=key, probabilities={key: sure}, confidence=sure),
                "done": Answer("yes_no", yes=done, confidence=0.9),
                "told": Answer("yes_no", yes=self.told, confidence=0.9)}


def worker(turns, decisions, *, answer=True, check=("yes", "looks right"), els=(), make_decider=None):
    """The worker on the made-up window. ``turns``: what the screen model does, naming controls as "@Apply"."""
    w0, inp, events, _els, client, checks = make([], answer=answer, check=check)
    page = Page()
    app = App(page)
    app.also = list(els)
    w0.executor.capture, w0.executor.elements = page, app
    w = ScreenWorker(executor=w0.executor, capture=page, elements=app, shell=w0.shell, settings=w0.settings, events=events,
                     client=client, checker=w0.checker, progress=lambda line: None,
                     decider=make_decider or ((lambda: decisions) if decisions is not None else None))
    client.turns = list(turns)
    listed = client.next

    async def named(text, pictures):
        turn = await listed(text, pictures)
        for a in turn.actions:
            wanted = str(a.args.get("id") or "")
            if wanted.startswith("@"):
                found = re.search(rf'(?m)^\W*(c\d+)\b[^\n"]*"{re.escape(wanted[1:])}', text)
                assert found, f"{wanted} is not in the list"
                a.args["id"] = found[1]
        return turn

    client.next = named
    return w, app, client, events, checks


def press(name, action="invoke"):
    return Action(CONTROL, {"id": f"@{name}", "action": action})


JOB = "Turn message previews on in the notification settings and apply it"


# =========================================================================== which step it takes


def test_sure_steps_are_pressed_without_the_screen_model_and_the_end_is_checked():
    d = Decisions(("Notifications", 0.97), ("Message previews", 0.95), ("Apply", 0.93), "done")
    w, app, client, _events, checks = worker([], d)
    out = run(w.run(JOB))
    assert out.state == "done" and out.checked == "yes" and out.summary == "looks right"
    assert app.pressed == ["Notifications", "Message previews", "Apply"] and app.on and app.applied
    assert client.seen == [] and len(checks) == 1


def test_it_reads_the_job_the_steps_and_each_controls_state():
    d = Decisions(("Notifications", 0.97), ("Message previews", 0.95), ("Apply", 0.93), "done")
    w, *_ = worker([], d)
    run(w.run(JOB))
    first, last = d.seen[0], d.seen[-1]
    assert JOB in first[0] and "No steps yet." in first[0]
    assert set(first[1]) >= {"other"} and not any('"Search"' in v for v in first[1].values())  # nothing to type into
    assert 'on tab "Notifications" -> done' in last[0] and 'on button "Apply" -> done' in last[0]
    assert not re.search(r"\bid=c\d", last[0])  # a number of an earlier list is another control's now
    assert any("on now" in v for v in last[1].values())
    assert any("came up with the last step" in v for v in d.seen[1][1].values())


@pytest.mark.parametrize("said", [("Notifications", 0.89), ("other", 0.99), ProviderError("quota"), RuntimeError("x")])
def test_unsure_none_of_these_or_an_error_leaves_the_step_to_the_screen_model(said):
    w, app, client, _events, checks = worker([[press("Apply")], [DONE]], Decisions(said))
    out = run(w.run("Apply the settings"))
    assert out.state == "done" and out.summary == "Done, said the screen model."
    assert app.pressed == ["Apply"] and len(client.seen) == 2 and len(checks) == 1


def test_a_decision_model_that_does_not_answer_in_time_is_left_waiting_and_soon_not_asked():
    d = Decisions(30, 30, ("Notifications", 0.99))
    w, app, client, *_ = worker([[press("Apply")], [press("Notifications", "select")], [DONE]], d)
    w.presser.timeout_s = 0.05
    assert run(w.run("Apply the settings")).state == "done"
    assert app.pressed == ["Apply", "Notifications"] and len(client.seen) == 3
    assert len(d.seen) == sw.QUICK_FAILS  # twice without an answer: not again in this job
    # Longer than an answer takes through Voxling's own service (1.05 to 1.47 s in the real run of 31 Dec 2026, where
    # a limit of 1.5 s cut two of eleven off), and much shorter than the screen model's reply that takes the step then.
    assert 2.0 <= fp.TIMEOUT_S <= 3.0


def test_why_a_quick_step_had_no_answer_is_said_and_a_call_that_failed_at_once_is_made_once_more(monkeypatch):
    from PIL import Image

    picture = Image.new("RGB", (64, 64))
    apply = Element(1, "button", "Apply", actions=("invoke",))

    def pick(d, **how):
        p = fp.Presser(lambda: d, **how)
        return run(p.pick("Apply the settings", [], {"c1": apply}, {"c1": 'button "Apply"'}, picture)), p

    d = Decisions(30)
    got, p = pick(d, timeout_s=0.05)
    assert got.why == fp.NO_ANSWER == "no answer in time" and got.element is None
    assert len(d.seen) == 1 and p.failed == 1  # a late answer is not asked for again: both would be waited for
    d = Decisions(ProviderError("gone"), ("Apply", 0.99))
    got, p = pick(d)
    assert got.element is apply and len(d.seen) == 2 and p.failed == 0  # failed at once: once more, and that counts
    d = Decisions(ProviderError("gone"), RuntimeError("x"), ("Apply", 0.99))
    got, p = pick(d)
    assert got.why == fp.CALL_FAILED == "the call failed" and len(d.seen) == 2 and p.failed == 1  # never a third
    monkeypatch.setattr(fp, "RETRY_WITHIN_S", -1.0)  # a failure that took its time
    d = Decisions(ProviderError("gone"), ("Apply", 0.99))
    got, p = pick(d)
    assert got.why == fp.CALL_FAILED and len(d.seen) == 1


def test_without_a_decision_model_the_screen_model_does_every_step():
    def broken():
        raise ProviderError("no key for it")

    for make_decider in (None, lambda: None, broken):
        w, app, client, *_ = worker([[press("Apply")], [DONE]], None, make_decider=make_decider)
        assert run(w.run("Apply the settings")).state == "done"
        assert app.pressed == ["Apply"] and len(client.seen) == 2


def test_another_decision_model_is_not_trusted_with_numbers_measured_on_this_one():
    d = Decisions(("Apply", 0.99))
    d.model = "clef-flash"
    w, app, client, *_ = worker([[press("Apply")], [DONE]], d)
    assert run(w.run("Apply the settings")).state == "done"
    assert d.seen == [] and len(client.seen) == 2
    assert fp.measured(Decisions()) and not fp.measured(d) and not fp.measured(None)
    d.model = "google/gemini-decision-2"  # the same one through OpenRouter
    assert fp.measured(d)


def test_the_quick_step_is_not_asked_again_and_again_in_a_job_it_has_no_press_for():
    d = Decisions(*[("other", 0.99)] * 9)
    w, app, client, *_ = worker([[press("Message previews", "toggle")] for _ in range(4)] + [[DONE]], d)
    app.open = "Notifications"
    assert run(w.run("Try the switch four times")).state == "done"
    assert len(d.seen) == sw.QUICK_COLD and len(client.seen) == 5
    d = Decisions(*[("other", 0.99)] * 9)
    w, app, client, *_ = worker([[press("Message previews", "toggle")], [press("Message previews", "toggle")],
                                 [press("Storage", "select")], [DONE]], d)
    app.open = "Notifications"
    assert run(w.run("Try the switch, then open the storage page")).state == "done"
    assert len(d.seen) == sw.QUICK_COLD + 1  # something new came up: it is asked once more


# =========================================================================== loops and wrong turns


def test_a_press_that_changed_nothing_goes_to_the_screen_model_and_is_not_made_twice():
    d = Decisions(("Apply", 0.99), ("Apply", 0.99), ("Apply", 0.99))
    w, app, client, *_ = worker([[press("Notifications", "select")], [DONE]], d)
    app.dead = {"Apply"}
    run(w.run("Apply the settings"))
    assert app.pressed == ["Apply", "Notifications"]  # also not on the next page, where it is there again
    assert "nothing on the screen changed" in client.seen[0][0] and len(d.seen) == 2


def test_a_switch_that_is_still_as_it_was_goes_to_the_screen_model():
    d = Decisions(("Notifications", 0.99), ("Message previews", 0.99), ("Apply", 0.99))
    w, app, client, *_ = worker([[DONE]], d)
    act = app.act

    def half(element, action, text=""):  # the window blinks, the switch stays off
        out = act(element, action, text)
        app.on = False
        return out

    app.act = half
    run(w.run(JOB))
    assert app.pressed == ["Notifications", "Message previews"]  # the third step was not the decision model's
    assert len(client.seen) >= 1 and len(d.seen) == 2


def test_it_is_not_led_round_in_a_circle():
    d = Decisions(("Notifications", 0.99), ("Storage", 0.99), ("Notifications", 0.99), ("Storage", 0.99),
                  ("Notifications", 0.99))
    w, app, client, *_ = worker([[DONE]], d)
    run(w.run("Look at the settings"))
    assert app.pressed == ["Notifications", "Storage", "Notifications"]  # and not a second time from the same window
    assert client.seen


def test_the_same_control_twice_in_a_row_is_the_screen_models_to_decide():
    d = Decisions(("Notifications", 0.99), ("Message previews", 0.99), ("Message previews", 0.99))
    w, app, client, *_ = worker([[DONE]], d)
    run(w.run(JOB))
    assert app.pressed == ["Notifications", "Message previews"] and app.on and client.seen


def test_one_of_several_controls_with_one_name_is_the_screen_models_to_pick():
    rows = [Element(0, "button", "Edit", rect=(200, 100 + 40 * i, 60, 30), actions=("invoke",)) for i in range(3)]
    w, app, client, *_ = worker([[DONE]], Decisions(("Edit", 0.99)), els=rows)
    run(w.run("Edit the second one"))
    assert app.pressed == [] and client.seen


def test_after_a_run_of_quick_steps_the_screen_model_has_a_look(monkeypatch):
    monkeypatch.setattr(sw, "QUICK_ROW", 2)
    d = Decisions(("Notifications", 0.99), ("Message previews", 0.99), ("Apply", 0.99))
    w, app, client, *_ = worker([[press("Apply")], [DONE]], d)
    assert run(w.run(JOB)).state == "done"
    assert app.pressed == ["Notifications", "Message previews", "Apply"] and len(d.seen) >= 2 and len(client.seen) == 2


# =========================================================================== finished


def test_finished_is_never_its_word_alone():
    d = Decisions("done", "done", "done")
    w, app, client, _events, checks = worker([[press("Apply")], [DONE]], d, check=("no", "Apply was not pressed"))
    out = run(w.run("Apply the settings"))
    assert out.state != "done"  # the check said no, every time
    assert d.seen and len(client.seen) >= 2 and len(checks) >= 2


def test_at_the_very_start_it_cannot_call_the_job_finished():
    w, _app, client, _events, checks = worker([[DONE]], Decisions("done"))
    out = run(w.run("Apply the settings"))
    assert out.state == "done" and len(client.seen) == 1 and len(checks) == 1


def test_a_finish_that_is_not_so_is_told_to_the_screen_model_which_goes_on():
    d = Decisions(("Notifications", 0.99), "done")
    answers = [("no", "the switch is still off"), ("yes", "it is on")]
    w, app, client, _events, checks = worker([[press("Message previews", "toggle")], [DONE]], d)

    async def checker(job, before, now, state):
        checks.append(state)
        return answers.pop(0)

    w.checker = checker
    out = run(w.run(JOB))
    assert out.state == "done" and app.on and len(checks) == 2
    assert "Voxling looked whether the job is done already: no: the switch is still off" in client.seen[0][0]


def test_a_job_that_wants_an_answer_is_ended_by_the_screen_model():
    d = Decisions(("Storage", 0.99), "done", told=0.97)
    w, _app, client, *_ = worker([[Action("finish", {"success": True, "summary": "3 GB."})]], d)
    out = run(w.run("Look in the settings how much storage is used and tell me"))
    assert out.summary == "3 GB." and len(client.seen) == 1


def test_its_own_finish_is_checked_by_another_model():
    asked = []

    async def slow(job, before, now, state):
        asked.append("slow")
        return "yes", "previews are on"

    async def quick(job, before, now, state):
        asked.append("quick")
        return "yes", ""

    quick.slow = slow
    d = Decisions(("Notifications", 0.99), ("Message previews", 0.99), "done")
    w, *_ = worker([], d)
    w.checker = quick
    assert run(w.run(JOB)).summary == "previews are on" and asked == ["slow"]
    w, *_ = worker([[press("Apply")], [DONE]], None)
    w.checker = quick
    asked.clear()
    assert run(w.run("Apply")).summary == "Done, said the screen model." and asked == ["quick"]


# =========================================================================== the last check


def _checker(decisions, reply):
    calls = []

    class Slow:
        async def stream(self, messages, **kw):
            calls.append(messages)
            yield reply

        async def aclose(self):
            pass

    return sw.model_checker(lambda spec: Slow(), "gemini:x", decider=lambda: decisions), calls


def _shots():
    w, *_ = worker([], None)

    async def two():
        return await w.shoot(), await w.shoot()

    return run(two())


@pytest.mark.parametrize("finished,slow,says", [(0.98, 0, "yes"), (0.96, 1, "no"), (0.02, 1, "no")])
def test_the_last_check_takes_only_a_sure_yes_from_the_decision_model(finished, slow, says):
    check, calls = _checker(Decisions(finished=finished), "NO: the switch is off")
    answer, _why = run(check("turn it on", *_shots(), "checkbox"))
    assert answer == says and len(calls) == slow
    assert run(check.slow("turn it on", *_shots(), ""))[0] == "no"


def test_the_last_check_is_the_slower_models_when_the_decision_model_fails():
    class Broken(Decisions):
        async def ask(self, jpeg, context, questions):
            raise ProviderError("quota")

    check, calls = _checker(Broken(), "YES: it is on")
    assert run(check("turn it on", *_shots(), "")) == ("yes", "it is on") and len(calls) == 1


# =========================================================================== the gate, secrets, money, private mode


def test_a_deletion_it_chose_still_asks_the_user_once():
    d = Decisions(("Storage", 0.99), ("Delete old backups", 0.99))
    w, app, client, events, _checks = worker([[press("Yes")], [DONE]], d)
    out = run(w.run("Delete the old backups in the storage settings"))
    assert out.state == "done" and app.deleted
    assert len(events.confirms) == 1 and "Delete old backups" in str(events.confirms[0])
    assert app.pressed == ["Storage", "Delete old backups", "Yes"]


def test_a_no_to_that_question_ends_it():
    d = Decisions(("Storage", 0.99), ("Delete old backups", 0.99), ("Delete old backups", 0.99))
    w, app, _client, events, _checks = worker([[DONE]], d, answer=False)
    out = run(w.run("Delete the old backups in the storage settings"))
    assert out.state == "declined" and not app.asking and app.pressed == ["Storage"]
    assert len(events.confirms) == 1


@pytest.mark.parametrize("name", [
    "Send", "Pay now", "Buy", "Place order", "Sign in", "I agree", "Accept all", "Install", "Reset settings", "OK", "Yes",
    "Don't save", "Empty Recycle Bin", "Shut down", "Akkoord", "Bevestigen", "Aceptar", "Vaciar papelera", "Accepter",
    "Se connecter", "موافق", "إرسال", "", "Share", "Join now", "Call Sam", "Leave meeting", "Block", "Cancel subscription",
    "Close without saving", "Run as administrator", "Compartir", "Cerrar sin guardar", "Partager", "Refuser", "Delen",
    "Annuleer abonnement", "مشاركة", "حظر", "إلغاء الاشتراك"])
def test_what_agrees_pays_sends_or_throws_away_is_the_screen_models_to_judge(name):
    e = Element(1, "button", name, actions=("invoke",))
    assert fp.leave_to_model(e)
    d = Decisions()
    got = fp.Presser(lambda: d).read({"next": Answer("choice", choice="c1", probabilities={"c1": 0.99})}, {"c1": e})
    assert got.element is None and got.why == "careful"


@pytest.mark.parametrize("name", ["Save", "Apply", "Next", "Notifications", "Delete", "Open", "Wednesday 23", "Ordering",
                                  "Opslaan", "Guardar", "Enregistrer", "حفظ", "Team call, 8:00 PM to 8:45 PM",
                                  "Sales report March 2026 v2", "Shared with me", "Close", "Cancel", "إلغاء"])
def test_plain_buttons_and_a_deletion_the_gate_asks_about_are_not(name):
    assert not fp.leave_to_model(Element(1, "button", name, actions=("invoke",)))


@pytest.mark.parametrize("role,actions,press_is", [
    ("button", ("invoke",), "invoke"), ("checkbox", ("toggle",), "toggle"), ("tab", ("select", "invoke"), "select"),
    ("row", ("invoke", "select"), "select"), ("row", ("select", "expand"), ""), ("combobox", ("expand",), "expand"),
    ("button", ("invoke", "expand"), ""), ("field", ("set_value",), ""), ("text", (), ""),
    ("field", ("invoke", "set_value"), ""), ("slider", ("invoke",), ""), ("image", ("invoke",), "")])
def test_only_a_control_with_one_exact_press_is_offered(role, actions, press_is):
    assert fp.press_for(Element(1, role, "x", actions=actions)) == press_is


def test_a_password_field_and_a_control_that_is_off_are_never_offered():
    assert fp.press_for(Element(1, "button", "x", actions=("invoke",), secure=True)) == ""
    assert fp.press_for(Element(1, "button", "x", actions=("invoke",), enabled=False)) == ""
    secret = Element(0, "button", "hunter2", "hunter2", rect=(200, 120, 90, 30), actions=("invoke",), secure=True)
    d = Decisions(("other", 0.99))
    w, *_ = worker([[DONE]], d, els=[secret])
    run(w.run("Apply the settings"))
    assert "hunter2" not in str(d.seen)


def test_it_gets_the_picture_the_worker_took_and_no_other(monkeypatch):
    """The worker's picture has password fields painted over and shows only the shared window."""
    seen = []
    monkeypatch.setattr(fp, "small_jpeg", lambda image, edge=fp.EDGE: seen.append(image) or b"jpeg")
    w, *_ = worker([[DONE]], Decisions(("other", 0.99)))
    shots = []
    shoot = w.shoot

    async def shooting(*a, **k):
        shots.append(await shoot(*a, **k))
        return shots[-1]

    w.shoot = shooting
    run(w.run("Apply the settings"))
    assert seen and all(any(image is s.image for s in shots) for image in seen)


def _google(answers, seen):
    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"answers": answers, "usage": {"total_input_tokens": 5000, "total_output_tokens": 0}})

    return GoogleDecisions("AIzaFAKE", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


NONE = {"next": {"type": "choice", "choice": "other", "probabilities": {"other": 0.99}},
        "done": {"type": "noul", "noul": 0.02}, "told": {"type": "noul", "noul": 0.02}}


def test_its_cost_is_booked_as_screen_work(monkeypatch):
    booked = []
    monkeypatch.setattr(spending, "record", lambda kind, model, usd, **kw: booked.append((kind, usd)))
    seen: list = []
    w, *_ = worker([[DONE]], None, make_decider=lambda: _google(NONE, seen))
    with spending.spend_kind("screen"):
        run(w.run("Apply the settings"))
    assert len(seen) == 1 and booked == [("screen", pytest.approx(0.0005))]
    booked.clear()
    run(_google(NONE, seen).ask(None, "", fp.questions({"c1": "x"})))
    assert booked[0][0] == "check"  # elsewhere it stays what it was


def test_with_everything_on_this_pc_no_online_decision_model_is_made(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from voxling.controller import Controller
    from voxling.core.config import Settings

    made = []
    monkeypatch.setattr("voxling.brain.decide.make_decider", lambda *a, **k: made.append(1) or Decisions())
    c = SimpleNamespace(settings=Settings(), secrets=SimpleNamespace(get=lambda n: "mock"))
    private.start(local=True)
    try:
        w, app, client, *_ = worker([[press("Apply")], [DONE]], None, make_decider=lambda: Controller._decider(c))
        assert run(w.run("Apply the settings")).state == "done"
        assert not made and app.pressed == ["Apply"] and len(client.seen) == 2
    finally:
        private.reset_for_tests()


def test_a_stop_while_it_thinks_ends_the_job_before_the_press():
    d = Decisions(("Apply", 0.99))
    w, app, client, *_ = worker([[DONE]], d)
    ask = d.ask

    async def stopped(*a):
        got = await ask(*a)
        w._should_stop = lambda: True
        return got

    d.ask = stopped
    out = run(w.run("Apply the settings"))
    assert out.state == "stopped" and app.pressed == [] and not client.seen


def test_steps_it_took_are_marked_and_logged_without_names(caplog):
    caplog.set_level("INFO", logger="voxling.worker")
    d = Decisions(("Notifications", 0.99), "done")
    w, *_ = worker([], d)
    run(w.run("Open the notification settings"))
    assert "(quick)" in caplog.text and "Notifications" not in caplog.text and QUICK == "quick"
