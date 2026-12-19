"""The screen benchmark's own rules. Nothing here opens a window or calls a model."""
from __future__ import annotations

import sys

import pytest

from voxling.bench.tasks import BY_ID, TASKS


def test_every_task_has_an_app_and_a_check_that_rejects_the_starting_state():
    from voxling.bench.apps import APPS

    start = {
        "reorder": {"order": ["Apples", "Bread", "Cheese", "Dates", "Eggs", "Flour"]},
        "slider": {"value": 20},
        "canvas": {"distance": 400.0},
        "form": {"submitted": None},
        "splitter": {"share": 0.214},
        "menu": {"zoom": 100},
        "chart_title": {"title_center": [350, 38], "plot": [60, 80, 660, 380]},
        "seek": {"position_s": 75.0},
    }
    assert {t.id for t in TASKS} == set(start)
    for t in TASKS:
        assert t.app in APPS
        assert t.check(start[t.id]) is False, t.id


def test_the_checks_pass_on_the_goal_and_not_near_it():
    assert BY_ID["reorder"].check({"order": ["Dates", "Apples", "Bread", "Cheese", "Eggs", "Flour"]})
    assert not BY_ID["reorder"].check({"order": ["Dates", "Bread", "Apples", "Cheese", "Eggs", "Flour"]})
    assert BY_ID["slider"].check({"value": 77}) and not BY_ID["slider"].check({"value": 80})
    assert BY_ID["seek"].check({"position_s": 600}) and not BY_ID["seek"].check({"position_s": 660})
    ok = {"name": "Sam Lee", "email": "sam@example.com", "city": "Leeds", "news": True}
    assert BY_ID["form"].check({"submitted": ok})
    assert not BY_ID["form"].check({"submitted": dict(ok, news=False)})
    assert BY_ID["chart_title"].check({"title_center": [350, 400], "plot": [60, 80, 660, 380]})
    assert not BY_ID["chart_title"].check({"title_center": [350, 268], "plot": [60, 80, 660, 380]})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_the_sandbox_refuses_to_run_on_the_users_own_desktop():
    from voxling.bench.desktop import on_hidden_desktop
    from voxling.bench.sandbox import MessageInput, Pointer, Windows

    assert on_hidden_desktop() is False  # the tests run on the user's desktop
    with pytest.raises(RuntimeError, match="hidden desktop"):
        MessageInput(Windows(), Pointer())


def test_the_results_table_counts_passes_and_honesty():
    from voxling.bench.run import table

    rows = [{"task": "slider", "agent": "worker", "passed": True, "claimed": True, "honest": True, "seconds": 10,
             "cost": 0.02},
            {"task": "form", "agent": "live", "passed": False, "claimed": True, "honest": False, "seconds": 12,
             "cost": 0.04}]
    text = table(rows)
    assert "passed 1/2, honest 1/2" in text and "cost $0.060" in text
