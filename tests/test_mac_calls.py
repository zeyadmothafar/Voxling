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
from voxling.core import people
from voxling.core.types import Usage
from voxling.mac import calendar_event, calls, features, guide, jobs, live, window
from voxling.mac.control import TargetApp
from voxling.mac.find import FindResult

from .test_mac_apps import folder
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
        monkeypatch.setattr(live, "OWN_VOICE_S", .02)
        w.talk.click()
        until(lambda: w.job._guide is not None and w.job._guide._connected)
        self.backend = self.h.backend

    def push(self, *events):
        for event in events:
            self.w.job._loop.call_soon_threadsafe(self.backend.push, event)

    @property
    def guide(self):
        return self.w.job._guide

    def on_loop(self, fn, *args):
        """Run ``fn`` on the conversation's thread, after everything that was pushed."""
        async def after():
            while self.backend._queue.qsize():
                await asyncio.sleep(0)
            for _ in range(20):  # the last event is taken off the queue before it is handled
                await asyncio.sleep(0)
            return fn(*args)

        # Asked for on the same thread, after the pushes: looking at the queue from here can find it empty before they arrive.
        done = asyncio.run_coroutine_threadsafe(after(), self.w.job._loop)
        until(done.done)
        return done.result()

    def user(self, line):
        self.push(LiveEvent("activity", active=True), LiveEvent("activity", active=False),
                  LiveEvent("transcript_in", text=line, final=True))
        until(lambda: line in self.w._said)

    def voice(self, words):
        """A whole turn of Voxling's, heard to its end."""
        self.push(LiveEvent("transcript_out", text=words), LiveEvent("audio", audio=b"voice"), LiveEvent("turn_complete"))
        self.on_loop(lambda: None)
        time.sleep(.05)

    def asked(self, id="c1"):
        """The question of this call is on the window, and the voice has asked it."""
        answer = self.result(id)
        assert answer["status"] == "needs_yes" and self.w.card.isVisible() and not self.w.ran
        self.voice("Shall I do that?")
        return answer

    def settled(self):
        """Everything said so far has reached the window."""
        self.on_loop(lambda: None)
        time.sleep(.03)
        QApplication.processEvents()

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


def test_any_installed_app_opens_at_once(talk, monkeypatch, tmp_path):
    folder(monkeypatch, tmp_path, {"System/TV": "com.apple.TV"})
    monkeypatch.setattr(jobs, "open_installed", lambda app: talk.w.ran.append(app.path) or "macOS took the request.")
    talk.user("ممكن تفتح لي أبل تي في")
    talk.call("open_app", app="Apple TV")
    assert talk.result() == {"ok": True, "checked": True, "result": "TV is open."}
    assert talk.w.ran == [str(tmp_path / "System" / "TV.app")] and not talk.w.card.isVisible() and talk.on


@pytest.mark.parametrize("yes", [True, False])
def test_an_app_that_works_by_itself_waits_for_the_yes(talk, monkeypatch, tmp_path, yes):
    folder(monkeypatch, tmp_path, {"Apps/Shut Down": {"bundle_id": "com.example.x", "CFBundleExecutable": "applet"}})
    monkeypatch.setattr(jobs, "open_installed", lambda app: talk.w.ran.append(app.value) or "macOS took the request.")
    talk.user("open Shut Down")
    talk.call("open_app", app="Shut Down")
    assert "as soon as it opens" in talk.asked()["details"]
    talk.user("yes" if yes else "no")
    until(lambda: not talk.w.card.isVisible())
    talk.settled()
    assert talk.w.ran == (["Shut Down"] if yes else [])


def test_the_model_has_the_tools_and_never_hears_of_a_review(talk, monkeypatch, tmp_path):
    folder(monkeypatch, tmp_path, {})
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
    asked = talk.asked()
    assert "16:00" in asked["details"]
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
    talk.asked()
    talk.user("yes")
    until(lambda: talk.backend.texts)
    talk.call("confirm", id="late")
    assert "already told" in talk.result("late")["error"] and talk.w.ran == ["Review"] and len(talk.backend.texts) == 1


@pytest.mark.parametrize("how", ["no", "button", "different"])
def test_a_no_runs_nothing(talk, how):
    talk.call("calendar_event", **EVENT)
    talk.asked()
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


def test_a_yes_after_other_words_is_no_yes_until_the_question_is_asked_again(talk):
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.user("what is the weather like")
    talk.voice("Sunny. Do you like that?")
    talk.user("yes")
    talk.call("confirm", id="c2")
    assert talk.result("c2")["status"] == "needs_yes" and "once more" in talk.result("c2")["error"] and not talk.w.ran
    talk.call("calendar_event", id="c3", **EVENT)  # the same call again: the old yes is worth nothing
    talk.asked("c3")
    talk.user("yes")
    until(lambda: talk.w.ran)
    assert talk.w.ran == ["Review"] and talk.on


@pytest.mark.parametrize("name, answer, chosen, address", [
    ("عمر", "الأول", "Omar Ali", "omar@example.com"), ("عمر", "the second one", "Omar Hassan", "omar.h@example.com"),
    ("Lina", "yes", "Lena Berg", "lena@example.com")])
def test_the_answer_to_which_person_need_not_say_the_name(talk, monkeypatch, tmp_path, name, answer, chosen, address):
    monkeypatch.setattr(people, "store_path", lambda: tmp_path / "people.json")
    people.PeopleStore().add_many([people.Person("Omar Ali", "omar@example.com"), people.Person("Omar Hassan", "omar.h@example.com"),
                                   people.Person("Lena Berg", "lena@example.com")])
    monkeypatch.setattr(jobs, "perform_mail", lambda draft: talk.w.ran.append(draft.people) or "Opened the draft.")
    talk.user(f"email {name} about lunch")
    talk.call("email_draft", to=name, subject="Lunch")
    asked = talk.result()
    assert asked["ok"] is False and chosen in asked["error"] and "@" not in asked["error"]
    talk.call("email_draft", id="c2", to=chosen, subject="Lunch")  # the model settles it by itself: no
    assert "did not say" in talk.result("c2")["error"] and not talk.w.card.isVisible()
    talk.user(answer)
    talk.call("email_draft", id="c3", to=chosen, subject="Lunch")
    assert address in talk.asked("c3")["details"]  # shown in full, and it still waits for a yes
    talk.user("yes")
    until(lambda: talk.w.ran)
    assert talk.w.ran == [((chosen, address),)]


# What the user said before they had heard the question is no answer to it.


def nothing_ran(talk, open_=True):
    talk.settled()
    assert not talk.w.ran and talk.w.card.isVisible() is open_ and talk.on


def test_the_request_itself_written_down_late_is_no_yes(talk):
    talk.push(LiveEvent("activity", active=True), LiveEvent("activity", active=False))  # "create a draft note", no words yet
    talk.push(FakeLiveBackend.tool_call("c1", "new_note"))
    talk.asked()
    talk.push(LiveEvent("transcript_in", text="create a draft note", final=True))
    nothing_ran(talk)
    talk.user("yes")  # and the question still stands
    until(lambda: talk.w.ran)


@pytest.mark.parametrize("line", ["Okay.", "yes please", "yes but at five"])
def test_an_okay_from_before_the_question_is_no_answer(talk, line):
    talk.push(LiveEvent("activity", active=True), LiveEvent("activity", active=False))
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.push(LiveEvent("transcript_in", text=line, final=True))
    nothing_ran(talk)


def test_a_yes_before_the_voice_has_asked_is_no_yes(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()  # on the window, and not a word aloud
    talk.user("yes")
    nothing_ran(talk)
    talk.voice("One moment.")  # that asks nothing
    talk.user("yes")
    nothing_ran(talk)
    talk.call("confirm", id="c2")
    talk.asked("c2")
    talk.user("yes")
    until(lambda: talk.w.ran)


def test_a_late_yes_to_one_question_is_no_yes_to_the_next(talk):
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.user("no wait, something else")
    talk.settled()
    talk.call("calendar_event", id="c2", **{**EVENT, "title": "First"})
    talk.asked("c2")
    talk.push(LiveEvent("activity", active=True), LiveEvent("activity", active=False))  # "yes", to the first one
    talk.on_loop(lambda: None)
    talk.w.card.button(NO).click()
    talk.call("calendar_event", id="c3", **{**EVENT, "title": "Second"})
    talk.asked("c3")
    talk.push(LiveEvent("transcript_in", text="yes", final=True))
    nothing_ran(talk)


def test_a_yes_over_the_voice_or_with_an_unknown_beginning_is_no_yes(talk):
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.h.speaker.is_playing = True  # the end of the question still sounds
    talk.user("okay")
    nothing_ran(talk)
    talk.h.speaker.is_playing = False
    talk.settled()
    talk.push(LiveEvent("transcript_in", text="yes", final=True))  # nothing heard it begin: it may be an echo
    nothing_ran(talk)
    talk.call("confirm", id="c2")
    assert "also press" not in talk.asked("c2")["error"]
    talk.call("confirm", id="c3")
    assert "also press Yes" in talk.asked("c3")["error"]
    talk.w.card.button(YES).click()  # the button always works
    until(lambda: talk.w.ran)


def test_words_that_come_after_the_voice_do_not_undo_the_question(talk):
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.push(LiveEvent("transcript_out", text=" Tomorrow at four."))
    talk.settled()
    talk.user("yes")
    until(lambda: talk.w.ran)


def test_anything_else_the_voice_says_takes_the_question_away(talk):
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.voice("By the way, would you like some music?")
    talk.user("yes")
    nothing_ran(talk)


def test_a_question_that_was_cut_off_was_not_asked(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.push(LiveEvent("transcript_out", text="Shall I open it?"), LiveEvent("audio", audio=b"voice"), LiveEvent("interrupted"))
    talk.settled()
    talk.user("yes")
    nothing_ran(talk)


def test_a_no_counts_at_any_time_after_the_question_came_up(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.h.speaker.is_playing = True
    talk.user("no")
    nothing_ran(talk, open_=False)
    talk.h.speaker.is_playing = False


# A failure of the service that does not end the conversation.


def test_the_window_goes_on_hearing_after_a_passing_failure(talk, monkeypatch):
    notes = []
    monkeypatch.setattr(talk.w.response, "note", notes.append)
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.push(LiveEvent("error", text="OpenAI is having trouble right now.", retryable=True))
    until(lambda: notes)
    assert "having trouble" in notes[0]
    assert talk.on and talk.w.card.isVisible()
    talk.user("no")
    nothing_ran(talk, open_=False)


# Results reach the model, whatever happens to its calls.


@pytest.fixture
def slow(talk, monkeypatch):
    go = threading.Event()

    def event(plan):
        assert go.wait(5)
        talk.w.ran.append(plan.subject)
        return "Opened the draft."

    monkeypatch.setattr(jobs, "perform_event", event)
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.user("yes")
    yield go
    go.set()


def test_the_result_is_told_when_the_service_takes_its_confirm_back(talk, slow):
    talk.call("confirm", id="c2")
    until(lambda: talk.w.calls._confirm)
    talk.push(LiveEvent("tool_cancel", ids=("c2",)))
    until(lambda: not talk.w.calls._confirm)
    slow.set()
    until(lambda: talk.backend.texts)
    assert "Opened the draft" in talk.backend.texts[0] and len(talk.backend.texts) == 1


def test_a_result_on_its_way_to_a_call_that_was_taken_back_is_told(talk):
    talk.push(FakeLiveBackend.tool_call("c9", "confirm"), LiveEvent("tool_cancel", ids=("c9",)))
    talk.on_loop(lambda: talk.guide._answer_call("c9", "confirm", {"ok": True, "result": "Opened the draft."}))
    until(lambda: talk.backend.texts)
    assert "Opened the draft" in talk.backend.texts[0]


def test_every_confirm_is_answered(talk, slow):
    talk.call("confirm", id="c2")
    talk.call("confirm", id="c3")
    until(lambda: len(talk.w.calls._confirm) == 2)
    slow.set()
    assert talk.result("c2")["ok"] is True and talk.result("c3")["ok"] is True


def test_a_new_question_brings_the_result_before_it_along(talk, monkeypatch):
    monkeypatch.setattr(calls, "CONFIRM_S", 5)
    talk.call("calendar_event", **EVENT)
    talk.asked()
    talk.user("yes")
    until(lambda: talk.w.calls._news)
    talk.call("new_note", id="c2")
    asked = talk.result("c2")
    assert asked["status"] == "needs_yes" and "draft" in asked["earlier_result"]["result"].lower()


def test_a_call_the_service_took_back_before_it_ran_does_not_run(talk, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(calls.Stories, "read", lambda self: go.wait(5) and (("One", "https://news.example.com/a"),))
    talk.call("open_page_links", what="stories", count=1)
    until(lambda: talk.w.calls.busy)
    talk.push(LiveEvent("tool_cancel", ids=("c1",)))
    talk.settled()
    go.set()
    until(lambda: not talk.w.calls.busy)
    assert not talk.w.card.isVisible() and not talk.w.ran and not talk.w.calls.asking


def test_a_folder_chosen_after_the_conversation_ended_starts_nothing(talk, monkeypatch):
    made = []
    monkeypatch.setattr(calls.Summaries, "read", lambda self: (("One", "https://news.example.com/a"),))
    monkeypatch.setattr(calls, "make", lambda *args: made.append(args) or "Saved.")
    monkeypatch.setattr(calls, "context", lambda *args: None)

    def choose(*_args):  # the conversation ends by itself while the picker is open
        talk.push(LiveEvent("closed"))
        until(lambda: talk.w.job is None)
        return "C:/somewhere"

    monkeypatch.setattr(calls.QFileDialog, "getExistingDirectory", choose)
    talk.call("summarize_pages", addresses=["https://news.example.com/a"])
    talk.result()
    talk.w.card.button(YES).click()
    until(lambda: talk.w.job is None and not talk.w.calls.busy)
    assert not made and talk.w.talk.isEnabled()


def test_a_second_question_does_not_take_the_place_of_the_first(talk):
    talk.call("calendar_event", **EVENT)
    talk.result()
    talk.call("new_note", id="c2")
    assert "already asks" in talk.result("c2")["error"]
    talk.voice("Shall I do that?")
    talk.call("confirm", id="c3")
    talk.asked("c3")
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
    talk.asked()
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
    talk.asked()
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
        assert not made
        talk.asked()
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
    assert guide._json_call('Use {"tool": "open_app"} for that') is None and guide._json_call('{"tool": 1} {"a": "b"}') is None
    # With a sentence around it, it is still the call, and never words on the screen.
    assert guide._json_call('I will open it. {"tool": "open_app", "args": {"app": "Notes"}} One moment.') == {
        "name": "open_app", "args": {"app": "Notes"}}


def test_the_worker_thread_never_touches_the_mac(typed, monkeypatch):
    """Calls are read, asked about and counted on the window's thread only."""
    threads = []
    take = typed.calls.take
    monkeypatch.setattr(typed.calls, "take", lambda call: threads.append(threading.current_thread()) or take(call))
    typed.ask("opne notes", ("open_app", {"app": "Notes"}), "Done.")
    assert threads == [threading.main_thread()]
