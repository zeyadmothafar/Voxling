"""The list of Windows-only tests stays true: every test in it exists, gives its reason, and is none of the Mac's own."""
from __future__ import annotations

import ast
from pathlib import Path

from .windows_only import WINDOWS_ONLY, windows_only

TESTS = Path(__file__).parent


def test_every_test_in_the_list_exists_and_has_a_reason():
    for file, tests in WINDOWS_ONLY.items():
        assert not file.startswith("test_mac_"), file
        tree = ast.parse((TESTS / file).read_text(encoding="utf-8"))
        there = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assert not set(tests) - there, file
        assert all(len(reason) > 10 for reason in tests.values()), file


def test_a_test_that_is_not_in_the_list_runs_everywhere():
    assert windows_only("test_win_paint.py", "test_a_stop_before_drawing_draws_nothing")
    assert not windows_only("test_win_paint.py", "test_that_is_new") and not windows_only("test_new.py", "test_areas")
