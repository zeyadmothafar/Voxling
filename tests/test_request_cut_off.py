"""Half a request starts nothing. On 27 Dec 2026 the service wrote down only the first half of a request that also gave
the event's name, day and time: a job opened Teams, ended as failed, and the user was asked for all of it again. No model, no window."""
from __future__ import annotations

import asyncio

import pytest

from tests import test_live_session as live
from tests.test_asked import _ended, _hand, _requests, _say
from tests.test_live_job_brain import _brain
from tests.test_live_job_worker import ScriptModel, call
from tests.test_work_goes_on import Calendar, finish
from voxling.brain.live import asked

HALF = "Show my calendar and then add."
REST = "an event on Friday at 3 pm and name it Budget review."


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path))
    monkeypatch.setattr(asked, "CUT_S", 0.3)
    monkeypatch.setattr(asked, "CUT_SPEAKING_S", 0.6)


def model() -> ScriptModel:
    return ScriptModel([[call("web.event", title="Budget review", when="on Friday at 3 pm")], finish(True, "It is made.")])


@pytest.mark.parametrize("line", [
    HALF, "Open the calendar and", "Create an event called", "I want you to create", "Make a", "Abre Teams y luego crea", "Crea un evento llamado",
    "Ouvre Teams et puis", "Open Teams en maak", "Crea una", "Ajoute une", "Maak een", "افتح تيمز ثم"])
def test_a_line_that_stops_in_the_middle(line):
    assert asked.cut_off(line)


@pytest.mark.parametrize("line", [
    "Open Teams.", "Create an event on Friday at 3 pm and name it Budget review.", "Open Teams and do it then", "Turn it on", "Ouvre-le", "Doe het",
    "What does it make?", "Create it", "Save it as well", "Show the calendar and add an event", "Yes and", "Abre las noticias y resume cada una", "Choisis-en une", "Open er een", "", "Abre Teams", "افتح تيمز"])
def test_a_whole_line_is_not_cut_off(line):
    assert not asked.cut_off(line)


def test_half_a_request_starts_no_job_and_the_model_is_told_once(monkeypatch):
    calendar, worker = Calendar(), model()

    async def main():
        h, _ = _brain(monkeypatch, worker, calendar.skills())
        await h.session.start()
        await _say(h, HALF)
        first = await _hand(h, "Show the calendar and add an event", "d1")
        assert first["started"] is False and "first half" in first["note"] and not _requests(worker)
        again = await _hand(h, "Show the calendar and add the event Budget review on Friday at 3 pm", "d2")  # it had heard the rest itself
        assert again["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())
    assert len(calendar.made) == 1


def test_the_same_half_is_not_refused_twice(monkeypatch):
    async def main():
        h, _ = _brain(monkeypatch, model(), Calendar().skills())
        await h.session.start()
        await _say(h, HALF)
        assert (await _hand(h, "Show the calendar and add an event", "d1"))["started"] is False
        assert (await _hand(h, "Show the calendar and add an event", "d2"))["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())


def test_the_rest_that_comes_a_moment_later_goes_with_the_job(monkeypatch):
    calendar, worker = Calendar(), model()
    monkeypatch.setattr(asked, "CUT_S", 3.0)

    async def main():
        h, _ = _brain(monkeypatch, worker, calendar.skills())
        await h.session.start()
        await _say(h, HALF)
        waiting = asyncio.ensure_future(_hand(h, "Show the calendar and add an event", "d1"))
        await asyncio.sleep(0.2)
        assert not _requests(worker)
        await _say(h, REST)
        assert (await waiting)["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())
    assert "Budget review" in _requests(worker)[0] and "on Friday at 3 pm" in _requests(worker)[0] and len(calendar.made) == 1


def test_a_job_whose_text_has_the_rest_starts_at_once(monkeypatch):
    calendar = Calendar()
    monkeypatch.setattr(asked, "CUT_S", 60.0)
    monkeypatch.setattr(asked, "CUT_SPEAKING_S", 60.0)

    async def main():
        h, _ = _brain(monkeypatch, model(), calendar.skills())
        await h.session.start()
        await _say(h, HALF)
        assert (await _hand(h, "Show the calendar and add the event Budget review on Friday at 3 pm", "d1"))["started"] is True
        await _ended(h)
        await h.session.stop()

    live.run(main())
    assert len(calendar.made) == 1
