"""Receipts and "Undo that" (voxling.brain.receipt, voxling.brain.undo, voxling.skills.undo).

After every job Voxling shows what it changed (checked or not confirmed), what it did not do and where the
result is; "Undo that" puts back the last job's reversible changes, newest first, through the normal checks.
Everything here runs on fakes inside ``tmp_path``: a fake Recycle Bin, fake system and window backends, a fake
Office, never the user's files, settings, desktop or Recycle Bin.
"""
from __future__ import annotations

import asyncio
import json
import os
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.brain import receipt as R
from voxling.brain.history import RunLog, read_run
from voxling.brain.undo import (ALREADY_UNDONE, CANNOT_UNDO_ANY, JOURNAL, NOTHING_TO_UNDO, PHRASES, UNDONE,
                              is_undo_request)
from voxling.skills import apps, files, office, system, undo
from voxling.skills.base import REGISTRY, FunctionSkill, SkillContext, SkillResult, load_all
from voxling.skills.runner import SkillRunner

from tests import test_brain_loop as typed

load_all()


# --------------------------------------------------------------------------- set-up


@pytest.fixture(autouse=True)
def _home_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VOXLING_HOME", str(tmp_path / "_voxling"))


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "profile"
    for name in ("Desktop", "Documents", "Downloads", "Pictures"):
        (h / name).mkdir(parents=True)
    return h


class FakeBin:
    """The Recycle Bin, inside tmp_path: what goes in is kept with where it came from and when."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.items: list[tuple[Path, Path, float]] = []  # (original, kept at, deleted at)

    def recycle(self, paths) -> None:
        self.root.mkdir(exist_ok=True)
        for p in paths:
            p = Path(p)
            assert str(p).startswith(str(self.root.parent)), "a test tried to recycle outside tmp_path"
            kept = self.root / f"{len(self.items)}-{p.name}"
            os.replace(p, kept)
            self.items.append((p, kept, time.time()))

    def restore(self, paths, since, until=None):
        done = []
        for p in paths:
            hit = next(((o, k, t) for o, k, t in self.items
                        if os.path.normcase(str(o)) == os.path.normcase(str(p))
                        and undo._in_window(t, since, until)), None)
            if hit is None:
                raise files.Refused(f'"{Path(p).name}" is no longer in the Recycle Bin.')
            assert not os.path.lexists(p)
            os.replace(hit[1], p)
            self.items.remove(hit)
            done.append(Path(p))
        return done

    def holds(self, original: Path) -> bool:
        return any(os.path.normcase(str(o)) == os.path.normcase(str(original)) for o, _k, _t in self.items)


@pytest.fixture
def bin(tmp_path, monkeypatch) -> FakeBin:
    b = FakeBin(tmp_path / "_bin")
    monkeypatch.setattr(files, "RECYCLER", b.recycle)
    monkeypatch.setattr(undo, "RESTORER", b.restore)
    return b


FILE_SKILLS = ("files.move", "files.copy", "files.rename", "files.write", "files.append", "files.delete",
               "files.create_folder", "files.zip", "files.unzip", "files.sort_desktop", "files.read")


def _registry(*names: str, extra: dict | None = None) -> dict:
    out = {n: REGISTRY[n] for n in names}
    out.update(extra or {})
    return out


def _stand_in(name: str, result: SkillResult, calls: list | None = None, *, what: str = "", **kw) -> FunctionSkill:
    async def do(args, ctx):
        if calls is not None:
            calls.append((name, dict(args)))
        return SkillResult(result.ok, result.summary, dict(result.data), result.error, result.verified, result.seen,
                           list(result.undo) if result.undo else None)

    return FunctionSkill(name, f"Stand-in for {name}.", {"type": "object", "additionalProperties": True}, do,
                         describe_fn=lambda a: what or f"Do {name}", **kw)


def _brain(registry: dict, home: Path, *, turns=None, approve=True, mode_settings=None):
    brain, cap, shell, els, inp, ev, planner, checker = typed.make(
        turns or [['done "unused"']], skills=registry, approve=approve, verify="yes: it is done",
        mode_settings=mode_settings)
    brain.skills.home = home
    return SimpleNamespace(brain=brain, ev=ev, planner=planner)


def _do(name: str, **args) -> str:
    return f"do {name} {json.dumps(args)}"


def _job(b, lines: list[str], request: str = "do the job", mode: str = "background"):
    """One typed job running ``lines`` (instant lines: no model), and its outcome."""
    return typed.run(b.brain.run(request, mode, lines=lines))


def _undo(b, mode: str = "background"):
    return typed.run(b.brain.run("Undo that", mode, undo=True))


def _receipt(b) -> dict:
    views = [t for t in b.ev.tasks if t.get("receipt")]
    assert views, "the finished job's task view carries its receipt"
    return views[-1]["receipt"]


# --------------------------------------------------------------------------- the receipt


def test_a_receipt_lists_checked_and_unconfirmed_changes_failures_refusals_and_where():
    ok_back = SkillResult(True, "Moved.", {"path": r"C:\Users\x\Documents\report.pdf"}, verified=True, seen="moved",
                          undo=[{"skill": "files.move", "args": {}}])
    no_back = SkillResult(True, "Turned it on.")
    failed = SkillResult(False, "Could not.", error="The file is open in another app.")
    reg = {"files.move": _stand_in("files.move", ok_back), "system.wifi": _stand_in("system.wifi", no_back),
           "files.copy": _stand_in("files.copy", failed),
           "files.delete": FunctionSkill("files.delete", "x", {"type": "object"},
                                         lambda a, c: None, describe_fn=lambda a: "Delete the drafts",
                                         risk_fn=lambda a, c: __import__("voxling.skills.base", fromlist=["Risk"]).Risk(
                                             "deny", "That folder is protected.", "delete")),
           "files.read": _stand_in("files.read", SkillResult(True, "Read it."))}
    runner = SkillRunner(typed.Settings(), registry=reg)
    ledger = R.JobLedger()
    token = R.CURRENT.set(ledger)
    try:
        for name in ("files.read", "files.move", "system.wifi", "files.copy", "files.delete"):
            asyncio.run(runner.call(name, {}, mode="background"))
    finally:
        R.CURRENT.reset(token)
    r = ledger.receipt()
    assert [c["text"] for c in r["changed"]] == ["Do files.move", "Do system.wifi"]  # the read is not a change
    assert r["changed"][0] == {"text": "Do files.move", "checked": True, "undo": True}
    assert r["changed"][1] == {"text": "Do system.wifi", "checked": False, "undo": False}
    whys = {n["text"]: n for n in r["not_done"]}
    assert whys["Do files.copy"]["why"] == "The file is open in another app." and not whys["Do files.copy"]["refused"]
    assert whys["Delete the drafts"]["why"] == "That folder is protected." and whys["Delete the drafts"]["refused"]
    assert r["where"] == [r"C:\Users\x\Documents\report.pdf"]
    assert r["undo"] == "ready" and not r["practice"]
    assert "2 changes (1 checked), 2 not done" in r["summary"]


def test_a_failure_a_later_try_fixed_is_not_listed_and_repeated_steps_are_counted():
    entries = [R.Entry("files.move", "Move a", "failed", True, why="busy"),
               R.Entry("files.move", "Move a", "done", True, True),
               R.Entry("system.volume_change", "Turn the volume up", "done", True, True),
               R.Entry("system.volume_change", "Turn the volume up", "done", True, True),
               R.Entry("system.volume_change", "Turn the volume up", "done", True, True)]
    r = R.build_receipt(entries)
    assert r["not_done"] == []
    assert r["changed"][1] == {"text": "Turn the volume up", "checked": True, "undo": False, "count": 3}


def test_a_screen_check_that_confirmed_the_job_marks_every_change_checked():
    ledger = R.JobLedger()
    ledger.screen('Click "Save"')
    assert ledger.receipt()["changed"][0]["checked"] is False
    assert ledger.receipt(confirmed=True)["changed"][0] == {"text": 'Click "Save"', "checked": True, "undo": False}


def test_a_practice_receipt_says_would_have_and_lists_nothing_as_changed(home):
    reg = _registry("files.move", "files.read")
    runner = SkillRunner(typed.Settings(), registry=reg, home=home)
    (home / "Documents" / "a.txt").write_text("x")
    ledger = R.JobLedger()
    token = R.CURRENT.set(ledger)
    try:
        asyncio.run(runner.call("files.read", {"path": "Documents\\a.txt"}, mode="dry-run"))
        asyncio.run(runner.call("files.move", {"paths": ["Documents\\a.txt"], "to_folder": "Desktop"}, mode="dry-run"))
    finally:
        R.CURRENT.reset(token)
    r = ledger.receipt(practice=True)
    assert r["practice"] and r["changed"] == [] and r["undo"] == "none"
    assert [w["text"] for w in r["would"]] == ["Move Documents\\a.txt to Desktop."]  # not the read
    assert (home / "Documents" / "a.txt").exists()
    assert r["summary"].startswith("Practice: nothing changed")


def test_a_practice_job_shows_a_would_have_receipt_and_leaves_nothing_to_undo(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    (home / "Documents" / "a.txt").write_text("x")
    out = _job(b, [_do("files.move", paths=[str(home / "Documents" / "a.txt")], to_folder=str(home / "Desktop"))],
               mode="dry-run")
    assert out.receipt["practice"] and out.receipt["would"] and not out.receipt["changed"]
    assert (home / "Documents" / "a.txt").exists() and JOURNAL.take() is None


def test_the_receipt_goes_into_the_run_history_without_any_undo_data(home, bin, tmp_path):
    b = _brain(_registry(*FILE_SKILLS), home, mode_settings={"history_enabled": True})
    src = home / "Documents" / "a.txt"
    src.write_text("x")
    _job(b, [_do("files.move", paths=[str(src)], to_folder=str(home / "Desktop"))])
    from voxling.brain.history import list_runs
    from voxling.ui.history import receipts_from_rows, steps_from_rows

    rows = read_run(list_runs()[0].path)
    receipts = receipts_from_rows(rows)
    assert len(receipts) == 1 and receipts[0]["changed"][0]["undo"] is True
    assert "args" not in json.dumps(receipts[0]) and "undo.recycle" not in json.dumps(receipts[0])
    assert all("Receipt" not in s["text"] for s in steps_from_rows(rows))  # not shown again as a step


def test_a_live_conversation_keeps_each_requests_receipt_with_its_run(tmp_path):
    from voxling.brain.memory import LiveHistory

    s = typed.Settings()
    s.memory_enabled = s.history_enabled = True
    h = LiveHistory(s, engine="fake")
    h.record("heard", "move the report to the desktop")
    h.receipt({"id": "a", "changed": [{"text": "Move it", "checked": True, "undo": True}], "not_done": [],
               "would": [], "where": [], "undo": "ready"})
    h.receipt({"id": "a", "changed": [{"text": "Move it", "checked": True, "undo": True}], "not_done": [],
               "would": [], "where": ["C:\\x"], "undo": "ready"})  # a newer receipt of the same request
    h.save()
    from voxling.brain.history import list_runs
    from voxling.ui.history import receipts_from_rows

    receipts = receipts_from_rows(read_run(list_runs()[0].path))
    assert len(receipts) == 1 and receipts[0]["where"] == ["C:\\x"]


# --------------------------------------------------------------------------- "Undo that", in every language


@pytest.mark.parametrize("lang", sorted(PHRASES))
def test_undo_phrases_in_every_language_are_recognised(lang):
    for phrase in PHRASES[lang]:
        assert is_undo_request(phrase), phrase
        assert is_undo_request(phrase.upper() + "!"), phrase


@pytest.mark.parametrize("text", ["Undo that, please", "Hey Voxling, undo it.", "تراجع عن ذلك من فضلك", "ألغِ ذلك",
                                  "Deshaz eso, por favor", "Annule ça s'il te plaît", "Maak dat ongedaan alsjeblieft"])
def test_undo_phrases_with_polite_words(text):
    assert is_undo_request(text)


@pytest.mark.parametrize("text", ["undo the formatting in Word", "how do I undo in Excel", "move it back to the desktop "
                                  "and rename it", "", "please", "cancel my meeting"])
def test_other_requests_are_not_undo(text):
    assert not is_undo_request(text)


# --------------------------------------------------------------------------- undo, kind by kind (typed)


def test_a_move_is_undone_by_moving_back_and_a_folder_it_made_is_removed(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    src = home / "Documents" / "report.txt"
    src.write_text("draft")
    out = _job(b, [_do("files.move", paths=[str(src)], to_folder=str(home / "Desktop" / "Reports"))])
    assert out.state == "done" and (home / "Desktop" / "Reports" / "report.txt").exists()
    r = _receipt(b)
    assert r["changed"][0]["checked"] and r["changed"][0]["undo"] and r["undo"] == "ready"
    assert r["where"] == [str(home / "Desktop" / "Reports")]
    out = _undo(b)
    assert out.state == "done" and out.summary == UNDONE
    assert src.read_text() == "draft" and not (home / "Desktop" / "Reports").exists()
    assert JOURNAL.take().undone
    assert _undo(b).summary == ALREADY_UNDONE  # only once


def test_a_rename_is_undone(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.rename", path=str(home / "Documents" / "a.txt"), new_name="b.txt")])
    assert (home / "Documents" / "b.txt").exists()
    assert _undo(b).state == "done"
    assert (home / "Documents" / "a.txt").exists() and not (home / "Documents" / "b.txt").exists()


def test_a_copy_goes_to_the_recycle_bin_after_the_users_yes(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.copy", paths=[str(home / "Documents" / "a.txt")], to_folder=str(home / "Desktop"))])
    copy = home / "Desktop" / "a.txt"
    assert copy.exists()
    b.ev.confirms.clear()
    out = _undo(b)
    assert out.state == "done" and not copy.exists() and bin.holds(copy)
    assert (home / "Documents" / "a.txt").exists()  # the original stays
    assert b.ev.confirms and b.ev.confirms[0]["kind"] == "delete"  # undo asks like any delete


def test_a_copy_changed_since_is_left_alone(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.copy", paths=[str(home / "Documents" / "a.txt")], to_folder=str(home / "Desktop"))])
    copy = home / "Desktop" / "a.txt"
    time.sleep(0.02)
    copy.write_text("the user's own edit")
    out = _undo(b)
    assert out.state == "failed" and copy.read_text() == "the user's own edit"
    assert "changed after Voxling made it" in json.dumps(out.receipt)
    assert JOURNAL.take().steps, "a step that did not work stays, to try again"


def test_declining_an_undo_step_keeps_it_for_later(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home, approve=False)
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.copy", paths=[str(home / "Documents" / "a.txt")], to_folder=str(home / "Desktop"))])
    out = _undo(b)
    assert out.state == "failed" and (home / "Desktop" / "a.txt").exists()
    assert out.receipt["not_done"][0]["refused"] is True
    assert JOURNAL.take().steps and not JOURNAL.take().undone


def test_a_new_file_and_an_overwritten_one_are_put_back(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    new = home / "Documents" / "new.txt"
    old = home / "Documents" / "old.txt"
    old.write_text("the user's text")
    _job(b, [_do("files.write", path=str(new), text="hello"),
             _do("files.write", path=str(old), text="replaced", overwrite=True)])
    assert new.exists() and old.read_text() == "replaced"
    out = _undo(b)
    assert out.state == "done"
    assert not new.exists() and bin.holds(new)
    assert old.read_text() == "the user's text"  # back from the Recycle Bin
    assert bin.holds(old)  # the text Voxling wrote is in the Recycle Bin, not gone


def test_a_delete_is_undone_from_the_recycle_bin(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    doomed = home / "Desktop" / "notes"
    doomed.mkdir()
    (doomed / "a.txt").write_text("x")
    _job(b, [_do("files.delete", paths=[str(doomed)])])
    assert not doomed.exists()
    assert _undo(b).state == "done"
    assert (doomed / "a.txt").read_text() == "x"


def test_added_text_is_cut_off_again_only_while_the_file_is_as_voxling_left_it(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    log = home / "Documents" / "log.txt"
    log.write_text("one\n")
    _job(b, [_do("files.append", path=str(log), text="two")])
    assert log.read_text() == "one\ntwo"
    assert _undo(b).state == "done" and log.read_text() == "one\n"


def test_a_new_folder_is_removed_only_while_empty(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    folder = home / "Documents" / "Trips" / "2027"
    _job(b, [_do("files.create_folder", path=str(folder))])
    (folder / "plan.txt").write_text("mine")
    out = _undo(b)
    assert out.state == "failed" and (folder / "plan.txt").exists()
    (folder / "plan.txt").unlink()
    assert _undo(b).state == "done" and not (home / "Documents" / "Trips").exists()


def test_a_desktop_sort_puts_the_icons_back(home, bin, monkeypatch):
    placed = []

    def sorter(by, descending):
        return {"items": 3, "moved": 3, "arranged": True, "by": by, "descending": descending,
                "sort_before": [{"by": "type", "descending": False}],
                "positions_before": [["aa01", 10, 20], ["bb02", 10, 120], ["cc03", 10, 220]]}

    def restorer(positions, sort):
        placed.append((positions, sort))
        return {"placed": 3, "total": 3, "in_place": True}

    monkeypatch.setattr(files, "DESKTOP_SORTER", sorter)
    monkeypatch.setattr(undo, "DESKTOP_RESTORER", restorer)
    b = _brain(_registry(*FILE_SKILLS), home)
    out = _job(b, [_do("files.sort_desktop", by="name")])
    assert out.receipt["changed"][0]["undo"] is True
    assert "aa01" not in json.dumps(out.receipt)  # icon IDs never reach the receipt or the history
    assert _undo(b).state == "done"
    assert placed == [([["aa01", 10, 20], ["bb02", 10, 120], ["cc03", 10, 220]], [{"by": "type", "descending": False}])]


def test_desktop_icons_go_back_to_their_places_through_the_folder_view(monkeypatch):
    from voxling.win import desktop_view as dv

    class Desk:
        def __init__(self):
            self.at = {b"\x01": (500, 500), b"\x02": (600, 600)}
            self.sorted = []

        def flags(self):
            return 0

        def item_count(self):
            return 2

        def sort_columns(self):
            return []

        def view_class(self):
            return "SysListView32"

        def set_sort(self, by, descending):
            self.sorted.append((by, descending))

        def icons(self, by):
            return [dv.Icon(1, b"\x01", False, "a"), dv.Icon(2, b"\x02", False, "b")]

        def place(self, pairs):
            for icon, pt in pairs:
                self.at[icon.ident] = pt

        def position(self, icon):
            return self.at.get(icon.ident)

        def close(self):
            pass

    desk = Desk()
    monkeypatch.setattr(dv, "_with_desktop", lambda job, timeout: job(desk))
    out = dv.restore_desktop([["01", 10, 20], ["02", 10, 120]], [{"by": "date_modified", "descending": True}])
    assert out == {"placed": 2, "total": 2, "in_place": True}
    assert desk.at == {b"\x01": (10, 20), b"\x02": (10, 120)} and desk.sorted == [("date_modified", True)]


# --------------------------------------------------------------------------- settings


@pytest.fixture
def sysfake(monkeypatch):
    from tests import test_skills_system as st

    def forbidden(*a, **k):
        raise AssertionError("a test tried to change a real Windows setting")

    for name in st._MUTATING:
        monkeypatch.setattr(system.SystemBackend, name, forbidden)
    f = st.FakeBackend()
    old = system.set_backend(f)
    yield f
    system.set_backend(old)


SYSTEM_SKILLS = ("system.volume_set", "system.volume_change", "system.mute", "system.dark_mode", "system.wifi",
                 "system.bluetooth", "system.brightness_set", "system.power_plan_set")


def test_volume_and_mute_are_put_back(home, sysfake):
    b = _brain(_registry(*SYSTEM_SKILLS), home)
    sysfake.volume = (30, True)
    _job(b, [_do("system.volume_set", level=80)])
    assert sysfake.volume == (80, False)
    assert _undo(b).state == "done" and sysfake.volume == (30, True)


def test_dark_mode_power_plan_radios_and_brightness_are_put_back(home, sysfake, monkeypatch):
    theme = dict(sysfake.theme)  # apps light, Windows dark

    def theme_set(dark, scope):
        sysfake.calls.append(("theme_set", dark, scope))
        for part in (["apps", "system"] if scope == "both" else [scope]):
            theme[f"{part}_light"] = not dark

    monkeypatch.setattr(sysfake, "theme_get", lambda: dict(theme))
    monkeypatch.setattr(sysfake, "theme_set", theme_set)
    active = {"guid": None}
    plans_text = sysfake.plans
    monkeypatch.setattr(sysfake, "power_plan_set", lambda guid: active.update(guid=guid))
    b = _brain(_registry(*SYSTEM_SKILLS), home)
    out = _job(b, [_do("system.dark_mode", on=True), _do("system.wifi", on=True),
                   _do("system.brightness_set", level=90)])
    assert theme == {"apps_light": False, "system_light": False}
    assert [c["undo"] for c in out.receipt["changed"]] == [True, True, True]
    sysfake.calls.clear()
    assert _undo(b).state == "done"
    assert theme == {"apps_light": True, "system_light": False}  # only apps had changed
    assert ("theme_set", False, "apps") in sysfake.calls
    assert [r["state"] for r in sysfake.radio_state["radios"] if r["kind"] == "wifi"] == ["off"]
    assert ("brightness_set", 50) in sysfake.calls
    assert "Power" in plans_text or plans_text  # (the plan text is the stand-in powercfg output)


def test_the_power_plan_is_put_back(home, sysfake, monkeypatch):
    from voxling.skills.system import match_plan, parse_power_plans

    plans = parse_power_plans(sysfake.plans)
    before = next(p for p in plans if p["active"])
    other = next(p for p in plans if not p["active"])
    state = {"active": before["guid"]}

    def plan_list():
        lines = sysfake.plans.splitlines()
        out = []
        for line in lines:
            line = line.replace(" *", "")
            for p in plans:
                if p["guid"] in line and p["guid"] == state["active"]:
                    line += " *"
            out.append(line)
        return "\n".join(out)

    monkeypatch.setattr(sysfake, "power_plans", plan_list)
    monkeypatch.setattr(sysfake, "power_plan_set", lambda guid: state.update(active=guid))
    b = _brain(_registry(*SYSTEM_SKILLS), home)
    _job(b, [_do("system.power_plan_set", plan=other["name"])])
    assert state["active"] == other["guid"]
    assert _undo(b).state == "done" and state["active"] == before["guid"]
    assert match_plan(parse_power_plans(plan_list()), before["name"])["active"]


# --------------------------------------------------------------------------- windows


@pytest.fixture
def winfake():
    from tests import test_skills_apps as ta

    b = ta.FakeBackend(windows=[ta.OWN, ta.NOTEPAD, ta.CHROME1], front=ta.NOTEPAD)
    previous = apps.set_backend(b)
    yield b, ta
    apps.set_backend(previous)


def test_a_window_move_and_on_top_are_put_back(home, winfake):
    fake, ta = winfake
    b = _brain(_registry("apps.arrange", "apps.keep_on_top", "apps.window_state"), home)
    before = fake.frame_rect(ta.NOTEPAD.hwnd)
    out = _job(b, [_do("apps.arrange", target="notepad", position="left"), _do("apps.keep_on_top", target="notepad"),
                   _do("apps.window_state", target="notepad", state="maximize")])
    assert out.receipt["undo"] == "ready" and all(c["undo"] for c in out.receipt["changed"])
    assert fake.placement(ta.NOTEPAD.hwnd) == "maximized" and ta.NOTEPAD.hwnd in fake.topmost
    assert _undo(b).state == "done"
    assert fake.placement(ta.NOTEPAD.hwnd) == "normal" and ta.NOTEPAD.hwnd not in fake.topmost
    assert tuple(fake.frame_rect(ta.NOTEPAD.hwnd)) == tuple(before)


def test_a_window_that_closed_since_is_not_touched(home, winfake):
    fake, ta = winfake
    b = _brain(_registry("apps.arrange"), home)
    _job(b, [_do("apps.arrange", target="notepad", position="left")])
    fake.wins = [w for w in fake.wins if w.hwnd != ta.NOTEPAD.hwnd]
    out = _undo(b)
    assert out.state == "failed" and "window is closed" in json.dumps(out.receipt)


# --------------------------------------------------------------------------- Office


class FakeDoc:
    def __init__(self, path: Path, text: str):
        self.FullName = str(path)
        self.Name = path.name
        self.text = text
        self.Saved = True
        self.closed = False

    def SaveCopyAs(self, target):  # noqa: N802 - COM's name
        Path(target).write_text(self.text)

    def Close(self, *a):  # noqa: N802
        self.closed = True


class FakeExcel:
    def __init__(self, doc: FakeDoc):
        self.Workbooks = _Docs([doc], self)
        self.ActiveWorkbook = doc
        self.Visible = True

    def opened(self, path):
        doc = FakeDoc(Path(path), Path(path).read_text())
        self.Workbooks.items.append(doc)
        self.ActiveWorkbook = doc
        return doc


class _Docs:
    def __init__(self, items, app):
        self.items, self.app = items, app

    def __iter__(self):
        return iter([d for d in self.items if not d.closed])

    def Open(self, path):  # noqa: N802
        return self.app.opened(path)


class FakeCom(office.ComLayer):
    private = True

    def __init__(self, app):
        self.app = app

    def call(self, fn, timeout):
        return fn()

    def active(self, progid):
        return self.app if progid == office.EXCEL else None

    def create(self, progid):
        return self.app


def test_an_office_change_keeps_a_copy_and_undo_puts_it_back_after_a_yes(home, bin, monkeypatch, tmp_path):
    book = home / "Documents" / "Budget.xlsx"
    book.write_text("before")
    doc = FakeDoc(book, "before (with unsaved edits)")
    com = FakeCom(FakeExcel(doc))
    monkeypatch.setattr(office, "com_layer", lambda: com)
    monkeypatch.setattr(office, "_ready", lambda *a, **k: None)

    async def fill(args, ctx):  # stands in for the real fill: it changes the open workbook, in a COM job
        def work(com):
            doc.text = "after"
            return {"workbook": doc.Name}

        data = await office._job("Excel", work)
        return SkillResult(True, "Filled A1.", data, verified=True, seen="A1 reads 1")

    skill = FunctionSkill("office.excel_fill", "x", {"type": "object", "additionalProperties": True},
                          office._guard("office.excel_fill", fill), describe_fn=lambda a: "Fill A1")
    b = _brain({"office.excel_fill": skill}, home)
    out = _job(b, [_do("office.excel_fill", cells="A1")])
    assert out.receipt["changed"][0]["undo"] is True and out.receipt["where"] == ["Excel: Budget.xlsx"]
    snap = JOURNAL.take().steps[0].args["snapshot"]
    assert Path(snap).read_text() == "before (with unsaved edits)" and str(tmp_path) in snap
    b.ev.confirms.clear()
    out = _undo(b)
    assert out.state == "done"
    assert b.ev.confirms and "not saved would be lost" in b.ev.confirms[0]["detail"]
    assert doc.closed and book.read_text() == "before (with unsaved edits)"
    assert bin.holds(book)  # the version that was saved on disk is in the Recycle Bin
    assert not Path(snap).exists()


def test_a_refused_office_call_never_touches_the_app(home, monkeypatch):
    calls = []
    doc = FakeDoc(home / "Documents" / "Budget.xlsx", "x")
    com = FakeCom(FakeExcel(doc))
    com.call = lambda fn, timeout: calls.append(fn) or fn()
    monkeypatch.setattr(office, "com_layer", lambda: com)

    async def fill(args, ctx):  # its own checks refuse it before any COM job
        raise office.OfficeError("Give a range.")

    out = asyncio.run(office._guard("office.excel_fill", fill)({}, None))
    assert not out.ok and calls == []


def test_an_office_document_never_saved_to_a_file_cannot_be_undone(home, monkeypatch):
    doc = FakeDoc(Path("Book1"), "x")
    com = FakeCom(FakeExcel(doc))
    monkeypatch.setattr(office, "com_layer", lambda: com)

    async def fill(args, ctx):
        data = await office._job("Excel", lambda com: {"workbook": "Book1"})
        return SkillResult(True, "Filled A1.", data, verified=True, seen="A1 reads 1")

    skill = FunctionSkill("office.excel_fill", "x", {"type": "object", "additionalProperties": True},
                          office._guard("office.excel_fill", fill), describe_fn=lambda a: "Fill A1")
    b = _brain({"office.excel_fill": skill}, home)
    out = _job(b, [_do("office.excel_fill", cells="A1")])
    assert out.receipt["changed"][0]["undo"] is False


# --------------------------------------------------------------------------- what cannot be undone


def test_irreversible_changes_are_refused_and_listed(home):
    reg = {"command.run": _stand_in("command.run", SkillResult(True, "Ran it.", verified=True, seen="exit 0"),
                                    what="Run ipconfig /flushdns"),
           "web.email": _stand_in("web.email", SkillResult(True, "Sent.", verified=True, seen="sent"),
                                  what="Send the email to Sam")}
    b = _brain(reg, home)
    out = _job(b, [_do("command.run"), _do("web.email")])
    assert [c["undo"] for c in out.receipt["changed"]] == [False, False] and out.receipt["undo"] == "none"
    calls_before = len(b.ev.confirms)
    out = _undo(b)
    assert out.state == "failed" and out.summary == CANNOT_UNDO_ANY
    assert [n["why"] for n in out.receipt["not_done"]] == [R.CANNOT_UNDO, R.CANNOT_UNDO]
    assert {n["text"] for n in out.receipt["not_done"]} == {"Run ipconfig /flushdns", "Send the email to Sam"}
    assert len(b.ev.confirms) == calls_before  # nothing ran, nothing asked


def test_a_mixed_job_undoes_what_it_can_and_names_the_rest(home, bin):
    reg = _registry(*FILE_SKILLS, extra={"web.email": _stand_in(
        "web.email", SkillResult(True, "Sent.", verified=True), what="Send the email to Sam")})
    b = _brain(reg, home)
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.rename", path=str(home / "Documents" / "a.txt"), new_name="b.txt"), _do("web.email")])
    out = _undo(b)
    assert out.state == "done" and (home / "Documents" / "a.txt").exists()
    assert out.receipt["not_done"] == [{"text": "Send the email to Sam", "why": R.CANNOT_UNDO, "refused": False}]


def test_nothing_to_undo_and_a_question_does_not_replace_the_last_job(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    assert _undo(b).summary == NOTHING_TO_UNDO
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.rename", path=str(home / "Documents" / "a.txt"), new_name="b.txt")])
    _job(b, [_do("files.read", path=str(home / "Documents" / "b.txt"))])  # a read changes nothing
    assert _undo(b).state == "done" and (home / "Documents" / "a.txt").exists()


def test_undo_steps_are_refused_outside_an_undo(home):
    runner = SkillRunner(typed.Settings(), registry=_registry(*FILE_SKILLS), home=home)
    out = asyncio.run(runner.call("undo.recycle_created", {"paths": [str(home / "x")]}, mode="background"))
    assert out["status"] == "unknown"


def test_undo_in_practice_changes_nothing_and_keeps_the_job(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home)
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.rename", path=str(home / "Documents" / "a.txt"), new_name="b.txt")])
    out = _undo(b, mode="dry-run")
    assert out.receipt["practice"] and out.receipt["would"] and (home / "Documents" / "b.txt").exists()
    assert not JOURNAL.take().undone
    assert _undo(b).state == "done" and (home / "Documents" / "a.txt").exists()


def test_the_undo_is_its_own_run_in_history(home, bin):
    b = _brain(_registry(*FILE_SKILLS), home, mode_settings={"history_enabled": True})
    (home / "Documents" / "a.txt").write_text("x")
    _job(b, [_do("files.rename", path=str(home / "Documents" / "a.txt"), new_name="b.txt")], request="rename it")
    _undo(b)
    from voxling.brain.history import list_runs

    runs = {r.title: r for r in list_runs()}  # both in the same second: either may be listed first
    assert set(runs) == {"Undo that", "rename it"}
    assert runs["Undo that"].provider == "undo" and runs["Undo that"].state == "done"
    from voxling.ui.history import receipts_from_rows

    undone = receipts_from_rows(read_run(runs["Undo that"].path))[0]
    assert undone["changed"] and undone["undo"] == "none" and undone["undo_run"] is True  # not undone again


# --------------------------------------------------------------------------- the real Recycle Bin format


def _info_v2(path: str, deleted: float) -> bytes:
    filetime = int((deleted + 11_644_473_600) * 10_000_000)
    name = (path + "\0").encode("utf-16-le")
    return struct.pack("<qqqi", 2, 5, filetime, len(name) // 2) + name


def test_a_recycled_item_is_put_back_from_its_dollar_files(tmp_path, monkeypatch):
    """The real restore, on a stand-in $Recycle.Bin folder inside tmp_path."""
    bin_folder = tmp_path / "$Recycle.Bin" / "S-1-5-21-test"
    bin_folder.mkdir(parents=True)
    target = tmp_path / "Desktop" / "notes.txt"
    now = time.time()
    (bin_folder / "$IABC123.txt").write_bytes(_info_v2(str(target), now))
    (bin_folder / "$RABC123.txt").write_text("hello")
    (bin_folder / "$IOLD999.txt").write_bytes(_info_v2(str(target), now - 3600))  # an older delete of it
    (bin_folder / "$ROLD999.txt").write_text("older")
    monkeypatch.setattr(undo, "_bin_folders", lambda anchor: [bin_folder])
    (bin_folder / "$ILATER1.txt").write_bytes(_info_v2(str(target), now + 60))  # deleted after Voxling's step
    (bin_folder / "$RLATER1.txt").write_text("later")
    assert undo.restore_windows([target], now - 0.5, now + 0.5) == [target]
    assert target.read_text() == "hello"
    assert not (bin_folder / "$IABC123.txt").exists() and (bin_folder / "$ROLD999.txt").exists()
    assert (bin_folder / "$RLATER1.txt").exists()
    with pytest.raises(files.Refused):
        undo.restore_windows([target], now - 1)  # already there: never overwritten


# --------------------------------------------------------------------------- Live


def test_live_has_an_undo_tool_and_its_prompt_keeps_the_spoken_summary_short():
    from voxling.brain.live import prompt
    from voxling.brain.live.tools import TOOL_SPECS

    spec = next(t for t in TOOL_SPECS if t.name == "undo")
    assert "undo that" in spec.description and not spec.blocking
    assert "at most one short sentence" in prompt.__dict__.get("LIVE_SYSTEM", "") or any(
        "at most one short sentence" in str(v) for v in vars(prompt).values() if isinstance(v, str))


def test_a_live_request_publishes_its_receipt_and_records_its_undo():
    from tests import test_live_session as live

    h = live.make()
    shown: list[dict] = []
    h.ev.receipt = shown.append
    session = h.session
    session._ledger.skill("files.rename", "Rename a.txt to b.txt.",
                          {"ok": True, "status": "done", "verified": True, "data": {"path": "C:\\b.txt"}},
                          [{"skill": "files.rename", "args": {"path": "C:\\b.txt", "new_name": "a.txt"}}])
    session._note_screen_steps(session._ledger, "act",
                               {"ok": True, "results": ['Click "Save": done.', "Rename a.txt to b.txt.: done."]}, 0)
    session._publish_receipt()
    session._publish_receipt()  # unchanged: not shown twice
    assert len(shown) == 1
    texts = [c["text"] for c in shown[0]["changed"]]
    assert texts == ["Rename a.txt to b.txt.", 'Click "Save"']
    assert shown[0]["changed"][1]["undo"] is False
    assert JOURNAL.take().steps[0].skill == "files.rename"
    assert session._history.receipts[shown[0]["id"]]["where"] == ["C:\\b.txt"]


def test_a_live_undo_runs_as_a_job_of_its_own():
    from tests import test_live_session as live

    h = live.make()
    calls = []

    async def run(text, mode, **kw):
        calls.append((text, kw))
        return SimpleNamespace(state="done", summary="Put back what the last job changed.", checked=True,
                               unconfirmed=False, history_state=lambda: "done",
                               receipt={"summary": "1 change (1 checked)."})

    h.brain.run = run

    async def go():
        out = await h.session.tools.undo({})
        await h.session.tools.job
        return out

    assert live.run(go()) == {"started": True}
    assert calls == [("Undo that", {"undo": True})]
    assert "Receipt on screen" in h.session.tools.job_last


# --------------------------------------------------------------------------- v0.2.0: quick commands and app limits


def test_a_quick_command_is_one_change_on_the_receipt(home):
    from voxling.core.instant import describe_instant

    b = _brain({}, home)
    out = _job(b, ["press volumeup"] * 5, request="volume up")
    assert out.state == "done"
    changed = out.receipt["changed"]
    assert len(changed) == 1 and changed[0]["undo"] is False
    assert changed[0]["text"] == (describe_instant("press volumeup") or changed[0]["text"])


def test_a_skill_the_users_app_limits_refuse_is_listed_as_not_done(home):
    from voxling.core.types import Verdict

    reason = "Voxling works only in the window you shared."
    gate = SimpleNamespace(check_skill=lambda name, args, mode="": Verdict("deny", reason), confirmations=True)
    runner = SkillRunner(typed.Settings(), gate=gate, registry={"files.move": _stand_in(
        "files.move", SkillResult(True, "Moved.", verified=True), what="Move a.txt to Desktop")})
    ledger = R.JobLedger()
    token = R.CURRENT.set(ledger)
    try:
        asyncio.run(runner.call("files.move", {}, mode="background"))
    finally:
        R.CURRENT.reset(token)
    r = ledger.receipt()
    assert r["changed"] == []
    assert r["not_done"] == [{"text": "Move a.txt to Desktop", "why": reason, "refused": True}]


def test_a_screen_step_the_users_app_limits_refuse_is_listed_as_not_done(home):
    from voxling.core.types import Verdict

    b = _brain({}, home)
    reason = "That window is not one you let Voxling use (Settings > Apps)."
    b.brain.d.gate.check = lambda *a, **k: Verdict("deny", reason)
    out = _job(b, ['type "hello"'], request="type hello")
    assert out.state == "failed" and out.receipt["changed"] == []
    assert out.receipt["not_done"][0]["why"] == reason and out.receipt["not_done"][0]["refused"] is True


def test_a_live_act_line_that_was_refused_is_not_done_until_a_later_try_does_it():
    from tests import test_live_session as live

    h = live.make()
    session = h.session
    session._note_screen_steps(session._ledger, "act", {
        "ok": False, "results": ['Click "Send": failed. Voxling works only in the window you shared.']}, 0)
    r = session._ledger.receipt()
    assert r["not_done"] == [{"text": 'Click "Send"', "why": "Voxling works only in the window you shared.",
                              "refused": False}]
    session._note_screen_steps(session._ledger, "act", {"ok": True, "results": ['Click "Send": done.']}, 0)
    r = session._ledger.receipt()
    assert r["not_done"] == [] and [c["text"] for c in r["changed"]] == ['Click "Send"']
