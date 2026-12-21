"""files.find gives the true total ("how many PDFs in Downloads"), not the size of its capped list.

Everything here runs in a temporary folder; the real Windows Search index is blocked by
``tests/conftest.py`` unless a test sets its own fake.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from voxling.brain import prompt as background_prompt
from voxling.brain.live import prompt as live_prompt
from voxling.skills import files
from voxling.skills.base import REGISTRY, SkillContext, load_all
from voxling.skills.runner import CATALOGUE_BUDGET, catalogue


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for name in ("Desktop", "Documents", "Downloads", "Pictures"):
        (tmp_path / name).mkdir()
    return tmp_path


@pytest.fixture
def ctx(home: Path) -> SkillContext:
    return SkillContext(settings=None, home=home)


def run(args: dict, ctx: SkillContext):
    return asyncio.run(REGISTRY["files.find"].run(args, ctx))


def fill(folder: Path, n: int, ext: str = "pdf", prefix: str = "doc") -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(n):
        p = folder / f"{prefix}{i:04d}.{ext}"
        p.write_bytes(b"x")
        out.append(p)
    return out


def downloads_with_120_pdfs(home: Path) -> list[Path]:
    down = home / "Downloads"
    pdfs = fill(down, 120)
    fill(down, 40, "docx", "letter")
    fill(down, 25, "png", "shot")
    return pdfs


# --------------------------------------------------------------------------- the total, past the limit


def test_120_pdfs_are_counted_with_the_list_capped_at_50(ctx, home):
    downloads_with_120_pdfs(home)
    result = run({"folder": "Downloads", "extensions": ["pdf"]}, ctx)
    data = result.data
    assert result.ok and data["count"] == 50 and len(data["matches"]) == 50
    assert data["total"] == 120 and data["total_exact"] is True
    assert data["stopped"] == "limit"
    assert result.summary.startswith("Found 120 matches") and "listed 50 (the limit of 50)" in result.summary
    assert "at least" not in result.summary


def test_an_index_answer_is_a_floor_and_count_walks_every_folder(monkeypatch, ctx, home):
    """The index can miss whole folders (on a real PC it knew 179 of 244 PDFs in Downloads)."""
    pdfs = downloads_with_120_pdfs(home)
    missed = fill(home / "Downloads" / "Archive" / "2024" / "scans" / "old", 30, prefix="scan")  # below depth 2
    asked = []

    def index(root, **kw):
        asked.append(root)
        return [str(p) for p in pdfs]  # less than a full page, and none of the missed folder

    monkeypatch.setattr(files, "SEARCH_INDEX", index)
    quick = run({"folder": "Downloads", "extensions": ["pdf"]}, ctx)
    assert quick.data["source"] == "index" and quick.data["count"] == 50
    assert quick.data["total"] == 120 and quick.data["total_exact"] is False
    assert quick.summary.startswith("Found at least 120 matches") and "count true" in quick.summary

    counted = run({"folder": "Downloads", "extensions": ["pdf"], "count": True}, ctx)
    assert counted.data["total"] == 150 == len(pdfs) + len(missed) and counted.data["total_exact"]
    assert counted.data["count"] == 50 and counted.summary.startswith("Found 150 matches")
    assert "at least" not in counted.summary and "count true" not in counted.summary


def test_a_full_index_page_is_counted_on_by_the_walk(monkeypatch, ctx, home):
    pdfs = downloads_with_120_pdfs(home)
    monkeypatch.setattr(files, "INDEX_ROWS_MAX", 100)
    monkeypatch.setattr(files, "SEARCH_INDEX", lambda root, **kw: [str(p) for p in pdfs[: kw["top"]]])
    result = run({"folder": "Downloads", "extensions": ["pdf"]}, ctx)
    assert result.data["total"] == 120 and result.data["total_exact"]
    assert result.data["count"] == 50 and result.data["source"] == "index"


def test_fewer_than_the_limit_is_still_exact(ctx, home):
    fill(home / "Downloads", 7)
    result = run({"folder": "Downloads", "extensions": ["pdf"]}, ctx)
    assert result.data["total"] == 7 == result.data["count"] and result.data["total_exact"]
    assert result.data["stopped"] == ""
    assert result.summary.startswith("Found 7 matches")


# --------------------------------------------------------------------------- subfolders


def test_subfolders_are_counted_and_the_result_says_so(monkeypatch, ctx, home):
    down = home / "Downloads"
    fill(down, 10)
    fill(down / "Papers", 30, prefix="paper")
    fill(down / "Papers" / "2025" / "Q1" / "deep", 20, prefix="deep")  # below the known folders' depth
    result = run({"folder": "Downloads", "extensions": ["pdf"]}, ctx)
    assert result.data["total"] == 60 and result.data["total_exact"]
    assert result.data["subfolders"] is True and "and its subfolders" in result.summary

    monkeypatch.setattr(SkillContext, "current_folder", lambda self: down)
    here = run({"scope": "current_folder", "extensions": ["pdf"]}, ctx)
    assert here.data["total"] == 10 and here.data["total_exact"]
    assert here.data["subfolders"] is False and "this folder only, not its subfolders" in here.summary


def test_the_open_folder_with_more_than_the_limit_counts_them_all(monkeypatch, ctx, home):
    """The case from the log: scope current_folder in a Downloads with more PDFs than the limit."""
    down = home / "Downloads"
    downloads_with_120_pdfs(home)
    monkeypatch.setattr(SkillContext, "current_folder", lambda self: down)
    result = run({"scope": "current_folder", "extensions": ["pdf"]}, ctx)
    assert result.data["count"] == 50 and result.data["total"] == 120 and result.data["total_exact"]


# --------------------------------------------------------------------------- extensions in either case


@pytest.mark.parametrize("given", [["pdf"], ["PDF"], [".Pdf"], [".PDF"]])
def test_an_extension_in_any_case_is_counted(ctx, home, given):
    down = home / "Downloads"
    for name in ("a.pdf", "B.PDF", "c.Pdf", "d.txt", "e.pdf.txt"):
        (down / name).write_bytes(b"x")
    result = run({"folder": "Downloads", "extensions": given}, ctx)
    assert result.data["total"] == 3 and result.data["total_exact"]


# --------------------------------------------------------------------------- the time cap


def test_a_count_cut_short_is_never_below_what_the_index_knows(monkeypatch, ctx, home):
    pdfs = downloads_with_120_pdfs(home)
    monkeypatch.setattr(files, "SEARCH_INDEX", lambda root, **kw: [str(p) for p in pdfs])
    monkeypatch.setattr(files, "FIND_SCAN_MAX", 10)  # the walk stops almost at once
    result = run({"folder": "Downloads", "extensions": ["pdf"], "count": True}, ctx)
    assert result.data["total"] == 120 and result.data["total_exact"] is False
    assert result.summary.startswith("Found at least 120 matches")


def test_count_cut_by_the_item_cap_says_at_least(monkeypatch, ctx, home):
    downloads_with_120_pdfs(home)
    monkeypatch.setattr(files, "FIND_SCAN_MAX", 80)
    result = run({"folder": "Downloads", "extensions": ["pdf"], "count": True}, ctx)
    data = result.data
    assert data["count"] == 50 and data["total_exact"] is False and 50 <= data["total"] < 120
    assert result.summary.startswith(f"Found at least {data['total']} matches")
    assert "count true" not in result.summary  # it already was


def test_counting_cut_by_its_time_cap_says_at_least(monkeypatch, ctx, home):
    downloads_with_120_pdfs(home)
    monkeypatch.setattr(files, "FIND_COUNT_TIME_S", -1.0)  # out of time the moment the list is full
    result = run({"folder": "Downloads", "extensions": ["pdf"]}, ctx)
    data = result.data
    assert data["count"] == 50 and data["total_exact"] is False and 50 <= data["total"] <= 120
    assert result.summary.startswith(f"Found at least {data['total']} matches")
    assert f'Say "at least {data["total"]}"' in result.summary and "stopped counting" in result.summary


def test_a_search_out_of_time_reports_at_least(monkeypatch, ctx, home):
    fill(home / "Documents", 30, "txt")
    clock = iter([0.0] + [1000.0] * 1000)
    monkeypatch.setattr(files, "_clock", lambda: next(clock))
    result = run({"folder": "Documents", "name": "*.txt", "time_limit_s": 1}, ctx)
    assert result.data["stopped"] == "time" and result.data["total_exact"] is False
    assert "at least" in result.summary and "there may be more" in result.summary


# --------------------------------------------------------------------------- speed


def test_counting_a_few_thousand_files_is_well_under_a_second(ctx, home):
    down = home / "Downloads"
    for i in range(6):
        fill(down / f"sub{i}", 400)
        fill(down / f"sub{i}", 200, "jpg", "img")
    for args in ({"folder": "Downloads", "extensions": ["pdf"]},
                 {"folder": "Downloads", "extensions": ["pdf"], "count": True}):
        start = time.perf_counter()
        result = run(args, ctx)
        took = time.perf_counter() - start
        assert result.data["total"] == 2400 and result.data["total_exact"]
        assert took < 1.0, f"{took:.2f} s"


# --------------------------------------------------------------------------- the model is told


def test_the_catalogue_stays_within_budget_and_the_prompts_route_how_many_to_the_total():
    listing = catalogue(load_all())
    assert len(listing.encode()) <= CATALOGUE_BUDGET
    for source in (background_prompt._SKILLS, live_prompt.system_instruction("background", skills="x")):
        assert '"How many" files' in source and "count true" in source and "data.total" in source
        assert '"at least"' in source
    assert "count?" in next(line for line in listing.splitlines() if line.startswith("files.find("))
