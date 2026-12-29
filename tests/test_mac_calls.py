"""The assistant acts: calls from a real conversation object with a pretend service, through the window, to a pretend Mac."""
from __future__ import annotations

import asyncio
from datetime import datetime
import os
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from tests.mac_window import away
from voxling.brain.live.base import LiveEvent
from voxling.brain.live.fake import FakeLiveBackend
from voxling.core.types import Usage
from voxling.mac import calendar_event, calls, features, guide, jobs, live, window
from voxling.mac.control import TargetApp
from voxling.mac.find import FindResult

from .test_mac_live import Harness

YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
EVENT = {"title": "Review", "when": "tomorrow at 4pm", "calendar": "Google Calendar"}


@pytest.fixture
def mac(monkeypatch):
    """A window with everything that would reach macOS replaced and recorded in ``ran``."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    ran = []
    monkeypatch.setattr(calendar_event, "_now", lambda: datetime(2026, 12, 21, 10, 0))
    monkeypatch.setattr(jobs, "perform_action", lambda action: ran.append(action.value) or "macOS took the request.")
    monkeypatch.setattr(jobs, "is_open", lambda action: True)
    monkeypatch.setattr(jobs, "perform_event", lambda event: ran.append(event.subject) or "Opened the draft.")
    monkeypatch.setattr(window, "microphone_status", lambda: "allowed")
    monkeypatch.setattr(calls, "CONFIRM_S", .2)
    w = window.Window()
    w.store = SimpleNamespace(get=lambda name: "fake-" + name)
    w.show()
    app.processEvents()
    w.ran = ran
    yield w
    away(w)


def until(true, seconds=5):
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(.003)
    assert true()


class Talk:
    """A conversation that is on. What the service sends arrives on the conversation's own thread, as in the app."""

    def __init__(self, w, monkeypatch):
        self.w, self.h = w, Harness(monkeypatch)
        monkeypatch.setattr(live, "TRANSCRIPT_GAP_S", .03)
        w.talk.click()
        until(lambda: w.job._guide is not None and w.job._guide._connected)
        self.backend = self.h.backend

    def push(self, *events):
        for event in events:
            self.w.job._loop.call_soon_threadsafe(self.backend.push, event)

    def user(self, line):
        self.push(LiveEvent("transcript_in", text=line, final=True))
        until(lambda: line in self.w._said)

    def call(self, name, id="c1", **args):
        self.push(FakeLiveBackend.tool_call(id, name, **args))

    def result(self, id="c1"):
        until(lambda: any(row[0] == id for row in self.backend.tool_results))
        return self.backend.result(id)

    @property
    def on(self):
        return self.w.job is not None and not self.w.job.stopped and not self.backend.closed


@pytest.fixture
def talk(mac, monkeypatch):
    made = Talk(mac, monkeypatch)
    yield made
    mac.stop()
    until(lambda: mac.job is None and not mac.calls.busy)


@pytest.mark.parametrize("line", ["could you get the browser up for me", "ممكن تفتح لي سفاري"])
def test_an_app_opens_at_once_and_the_model_hears_what_really_happened(talk, line):
    talk.user(line)
    talk.call("open_app", app="Safari")
    assert talk.result() == {"ok": True, "checked": True, "result": "Safari is open."}
    assert talk.w.ran == ["Safari"] and not talk.w.card.isVisible() and talk.on


def test_the_model_has_the_tools_and_never_hears_of_a_review(talk):
    names = {tool.name for tool in talk.backend.tools}
    assert {"open_app", "calendar_event", "email_draft", "several_steps", "confirm"} <= names
    talk.user("open the TV app and sign me in")
    talk.call("open_app", app="TV")
    answer = talk.result()
    assert answer["ok"] is False and "review" not in str(answer).lower() and not talk.w.ran
    assert not talk.w.card.isVisible() and talk.on


@pytest.mark.parametrize("name, args", [("act", {"command": "click 1 1"}), ("open_app", {}), ("click_button", {"label": "Send"})])
def test_a_refused_call_changes_nothing_and_the_model_is_told(talk, name, args):
    talk.call(name, **args)
    answer = talk.result()
    assert answer["ok"] is False and answer["error"]
    assert not talk.w.ran and not talk.w.card.isVisible() and talk.on


@pytest.mark.parametrize("answer", ["yes", "Yes please.", "نعم", "oui"])
def test_a_spoken_yes_runs_it_and_the_voice_goes_on(talk, answer):
    talk.user("put a review in my calendar tomorrow at four")
    talk.call("calendar_event", **EVENT)
    asked = talk.result()
    assert asked["status"] == "needs_yes" and "16:00" in asked["details"]
    assert talk.w.card.isVisible() and not talk.w.ran
    assert talk.w.job._guide._user_asked
    talk.user(answer)
    talk.call("confirm", id="c2")
    assert talk.result("c2")["ok"] is True
    assert talk.w.ran == ["Review"] and not talk.w.card.isVisible() and talk.on
    assert not talk.backend.texts  # told once


def test_the_button_is_a_yes_too_and_the_model_is_told(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.w.card.button(YES).click()
    until(lambda: talk.backend.texts)
    assert talk.w.ran == ["Review"] and "pressed Yes" in talk.backend.texts[0] and '"ok": true' in talk.backend.texts[0]
    assert talk.on and not talk.w.job._guide._user_asked


def test_a_yes_without_a_word_from_the_model_is_told_once(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.user("yes")
    until(lambda: talk.backend.texts)
    talk.call("confirm", id="late")
    assert "already told" in talk.result("late")["error"] and talk.w.ran == ["Review"] and len(talk.backend.texts) == 1


@pytest.mark.parametrize("how", ["no", "button", "different"])
def test_a_no_runs_nothing(talk, how):
    talk.call("calendar_event", **EVENT)
    talk.result()
    if how == "button":
        talk.w.card.button(NO).click()
        until(lambda: talk.backend.texts)
        assert "said no" in talk.backend.texts[0]
    else:
        talk.user("no" if how == "no" else "yes but at five")
        talk.call("confirm", id="c2")
        assert talk.result("c2")["ok"] is False
    assert not talk.w.ran and not talk.w.card.isVisible() and talk.on


def test_the_model_can_not_agree_for_the_user(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.call("confirm", id="c2")
    assert talk.result("c2")["status"] == "needs_yes"
    talk.push(LiveEvent("transcript_out", text="Yes."))
    talk.call("calendar_event", id="c3", **EVENT)  # asking again is no yes either
    assert talk.result("c3")["status"] == "needs_yes" and not talk.w.ran and talk.w.card.isVisible()


def test_a_yes_after_other_words_needs_the_question_again(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.user("what is the weather like")
    talk.user("yes")
    talk.call("confirm", id="c2")
    assert "once more" in talk.result("c2")["error"] and not talk.w.ran
    talk.call("calendar_event", id="c3", **EVENT)  # what the card shows, and the user has agreed
    assert talk.result("c3")["ok"] is True and talk.w.ran == ["Review"]


def test_a_second_question_does_not_take_the_place_of_the_first(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.call("new_note", id="c2")
    assert "already asks" in talk.result("c2")["error"]
    talk.user("yes")
    until(lambda: talk.w.ran)
    assert talk.w.ran == ["Review"]


def test_a_yes_while_something_else_runs_waits_its_turn(talk, monkeypatch):
    """Never two things at once, and each result goes to the request it belongs to."""
    go, running = threading.Event(), []

    def slow(action):
        running.append(action.value)
        assert go.wait(5)
        talk.w.ran.append(action.value)
        return "macOS took the request."

    monkeypatch.setattr(jobs, "perform_action", slow)
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.call("open_app", id="c2", app="Notes")
    until(lambda: running)
    talk.user("yes")
    talk.call("confirm", id="c3")
    assert talk.w.ran == []
    go.set()
    assert talk.result("c2")["result"] == "Notes is open." and "draft" in talk.result("c3")["result"].lower()
    assert talk.w.ran == ["Notes", "Review"] and talk.on


def test_an_opening_leaves_the_open_question_alone(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.call("open_app", id="c2", app="Notes")
    assert talk.result("c2")["ok"] is True
    until(lambda: talk.w.job._guide._user_asked)
    assert talk.w.card.isVisible() and talk.w.calls.asking and talk.w.ran == ["Notes"]


def test_voxlings_own_yes_from_the_speakers_is_not_the_users(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    guide_ = talk.w.job._guide
    guide_._last_said = "Shall I do it, yes or no?"
    talk.h.speaker.is_playing = True
    talk.push(LiveEvent("transcript_in", text="yes", final=True))
    until(lambda: not talk.backend._queue.qsize())
    time.sleep(.05)
    QApplication.processEvents()
    assert not talk.w.ran and talk.w.card.isVisible() and talk.on
    talk.h.speaker.is_playing = False


def test_several_steps_need_one_yes(talk):
    talk.call("several_steps", steps=[{"do": "open_app", "app": "Notes"}, {"do": "calendar_event", **EVENT}])
    asked = talk.result()
    assert "2 steps" in asked["question"] and "Notes" in asked["details"] and "16:00" in asked["details"] and not talk.w.ran
    talk.user("yes")
    until(lambda: talk.backend.texts)
    assert talk.w.ran == ["Notes", "Review"] and talk.on


@pytest.mark.parametrize("found, clicks", [("same", 1), ("moved", 0), ("ocr", 0)])
def test_a_click_is_asked_about_and_looked_for_again(talk, monkeypatch, found, clicks):
    target, made, lookups = TargetApp(345, "com.example.app", "Example", 46), [], []
    talk.w.native = SimpleNamespace(previous_app=lambda: target, click=lambda *args, **kwargs: made.append(args))

    def search(label, *, pid, exact):
        lookups.append(label)
        assert pid == target.pid and exact
        return FindResult((101 if found == "moved" and len(lookups) == 2 else 100, 200), "Library", found != "ocr",
                          "ocr" if found == "ocr" else "accessibility", pid)

    monkeypatch.setattr(features, "find_on_screen", search)
    talk.call("click_button", label="Library")
    answer = talk.result()
    if found == "ocr":
        assert answer["ok"] is False and "status" not in answer
    else:
        assert answer["status"] == "needs_yes" and not made
        talk.user("yes")
        until(lambda: talk.backend.texts)
        assert ('"ok": true' in talk.backend.texts[0]) is bool(clicks)
    assert len(made) == clicks and talk.on


def test_ending_the_voice_takes_an_open_question_back(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.w.stop()
    until(lambda: talk.w.job is None)
    assert not talk.w.card.isVisible() and not talk.w.ran and not talk.w.calls.asking and talk.w.talk.isEnabled()


# --------------------------------------------------------------------------- typed requests


class Model:
    """The text model: ``answers`` in turn, each a text or (tool, arguments)."""

    model = "pretend"
    answers: list = []
    seen: list = []

    def __init__(self, key, model=""):
        pass

    async def next(self, system, tools, contents):
        Model.seen.append((system, [tool.name for tool in tools], [dict(content) for content in contents]))
        answer = Model.answers.pop(0)
        part = {"text": answer} if isinstance(answer, str) else {"functionCall": {"name": answer[0], "args": answer[1]}}
        return {"role": "model", "parts": [part]}, Usage()

    async def aclose(self):
        pass


@pytest.fixture
def typed(mac, monkeypatch):
    monkeypatch.setattr(guide, "GeminiWorkerModel", Model)
    Model.seen = []

    def ask(text, *answers, during=lambda: None):
        Model.answers = list(answers)
        mac.input.setText(text)
        mac.submit.click()
        during()
        until(lambda: mac.job is None and not mac.calls.busy)
        return mac.response.toPlainText()

    mac.ask = ask
    return mac


@pytest.mark.parametrize("text", ["opne safri plz", "ممكن تفتح لي المتصفح"])
def test_a_slip_or_arabic_reaches_the_right_tool(typed, text):
    assert typed.ask(text, ("open_app", {"app": "Safari"}), "Safari is **open**.") == "Safari is open."
    assert typed.ran == ["Safari"]
    assert "confirm" not in Model.seen[0][1]
    assert Model.seen[1][2][-1]["parts"][0]["functionResponse"]["response"]["result"] == "Safari is open."


@pytest.mark.parametrize("yes", [True, False])
def test_a_typed_request_waits_for_the_button(typed, yes):
    def press():
        until(typed.card.isVisible)
        assert "16:00" in typed.card.informativeText() and not typed.ran
        typed.card.button(YES if yes else NO).click()

    typed.ask("اعمل اجتماع مراجعة بكرة الساعة ٤", ("calendar_event", EVENT), "Told.", during=press)
    assert typed.ran == (["Review"] if yes else [])
    assert Model.seen[1][2][-1]["parts"][0]["functionResponse"]["response"]["ok"] is yes


def test_an_unknown_request_is_answered_without_a_review(typed):
    assert "review" not in typed.ask("play some music", ("open_app", {"app": "Music"}), "I can't play music on a Mac yet.")
    assert not typed.ran and Model.seen[1][2][-1]["parts"][0]["functionResponse"]["response"]["ok"] is False


def test_stop_takes_the_question_back(typed):
    def stop():
        until(typed.card.isVisible)
        typed.stop_button.click()

    typed.ask("plan a review", ("calendar_event", EVENT), "never said", during=stop)
    assert not typed.ran and not typed.card.isVisible() and typed.status.text() == "Stopped"


def test_the_conversation_is_remembered_until_it_is_cleared(typed):
    typed.ask("Who wrote Emma?", "Jane Austen.")
    typed.ask("When?", "In 1815.")
    said = [content["parts"][0]["text"] for content in Model.seen[1][2]]
    assert said == ["Who wrote Emma?", "Jane Austen.", "When?"]
    typed.response.forget.click()
    typed.ask("And now?", "What do you mean?")
    assert len(Model.seen[2][2]) == 1
    typed._past_with = "openai"  # said to another service: this one does not get it
    typed.ask("Hello?", "Hi.")
    assert len(Model.seen[3][2]) == 1


def test_openai_calls_a_tool_with_a_line_of_json(monkeypatch):
    sent, raws = [], ['```json\n{"tool": "open_app", "args": {"app": "Notes"}}\n```', "Notes is open."]

    class Provider:
        last_usage = Usage()

        def __init__(self, model, *, key):
            pass

        async def stream(self, messages, **kwargs):
            sent.append(messages)
            yield raws.pop(0)

        async def aclose(self):
            pass

    async def use(call_id, name, args):
        assert (name, args) == ("open_app", {"app": "Notes"})
        return {"ok": True, "result": "Notes is open."}

    monkeypatch.setattr(guide, "OpenAIProvider", Provider)
    answer = asyncio.run(guide.ask("fake", "notes pls", provider="openai", use=use, past=[("user", "Hi"), ("assistant", "Hello")]))
    assert answer.text == "Notes is open." and [m.role for m in sent[0]] == ["system", "user", "assistant", "user"]
    assert "The tool's result" in sent[1][-1].text
    assert guide._json_call('Use {"tool": "open_app"} for that') is None


def test_the_worker_thread_never_touches_the_mac(typed, monkeypatch):
    """Calls are read, asked about and counted on the window's thread only."""
    threads = []
    take = typed.calls.take
    monkeypatch.setattr(typed.calls, "take", lambda call: threads.append(threading.current_thread()) or take(call))
    typed.ask("opne notes", ("open_app", {"app": "Notes"}), "Done.")
    assert threads == [threading.main_thread()]
