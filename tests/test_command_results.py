"""What a finished ``command.run`` proves, and what it leaves running (audit findings M1, M2, M3).

M1: exit code 0 is the command's own report, not a read-back. A command that may change something ends
"finished, not confirmed" unless a read-only check run right after it shows the expected text; a command
that only reads (``Get-Date``, ``dir``, ``ipconfig``) changes nothing, so its output is the answer.

M2: after a timeout or a stop, the job is ended and asked until it is empty (about 2 s); what is left is
ended by the process ids the job lists, and anything that still runs is said on the result and the receipt.

M3: when a command finishes and programs it started still run, a window the user can see stays open (and
the receipt says so), and hidden background programs are closed, unless the command clearly started a
program on purpose (``Start-Process``, ``start``).

Most tests use stand-in jobs and a stand-in ``run_command``. The few real ones start only hidden, short
Python children of their own, and end them at teardown.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from vayke.brain import receipt as R
from vayke.brain.evidence import skill_verdict
from vayke.core.config import Settings
from vayke.skills import command as cm
from vayke.skills.base import REGISTRY, SkillContext, SkillResult
from vayke.skills.runner import NOT_CHANGED_ERROR, SkillRunner, _held_to_contract

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def ctx(home: Path, policy: str = "ask") -> SkillContext:
    return SkillContext(settings=SimpleNamespace(command_policy=policy), home=home)


def run(args: dict, context: SkillContext) -> SkillResult:
    return asyncio.run(cm._run(args, context))


def _res(code: int = 0, out: str = "", **extra) -> dict:
    return {"exit_code": code, "stdout": out, "stderr": "", "stdout_truncated": False, "stderr_truncated": False,
            "timed_out": False, "stopped": False, "seconds": 0.1, **extra}


class FakeRuns:
    """A stand-in ``run_command``: each command text gets its own exit code and output."""

    def __init__(self, outputs: dict[str, dict] | None = None) -> None:
        self.outputs = outputs or {}
        self.calls: list[str] = []

    def __call__(self, command, shell, cwd, timeout, stop=None, **kw):
        self.calls.append(command)
        return dict(self.outputs.get(command) or _res())


@pytest.fixture
def fake(monkeypatch):
    runs = FakeRuns()
    monkeypatch.setattr(cm, "run_command", runs)
    monkeypatch.setattr(cm.sys, "platform", "win32")
    return runs


def _approve():
    async def yes(_question: dict) -> bool:
        return True

    return yes


def _through_runner(args: dict, home: Path) -> tuple[dict, dict]:
    """One call through the real runner (the user says yes), and its job's receipt."""
    runner = SkillRunner(Settings(), registry={"command.run": REGISTRY["command.run"]}, home=home)
    ledger = R.JobLedger()
    token = R.CURRENT.set(ledger)
    try:
        out = asyncio.run(runner.call("command.run", args, mode="background", confirm=_approve()))
    finally:
        R.CURRENT.reset(token)
    return out, ledger.receipt()


# --------------------------------------------------------------------------- M1: exit code 0 is no proof


def test_exit_code_zero_of_a_change_is_reported_but_not_confirmed(fake, tmp_path):
    res = run({"command": "New-Item -ItemType Directory demo", "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.ok and res.data["exit_code"] == 0
    assert res.verified is None and not res.seen, "exit code 0 alone was taken as a read-back"
    assert "not confirm" in res.summary.lower() or "does not prove" in res.summary.lower()
    held = _held_to_contract(REGISTRY["command.run"], "command.run", res)
    assert "unconfirmed" in held.data
    out = held.for_model() | {"status": "done"}
    assert skill_verdict(out) is False  # the request stays unproven until a check confirms it


def test_through_the_runner_the_receipt_says_not_confirmed(fake, tmp_path):
    out, receipt = _through_runner({"command": "Rename-Item a.txt b.txt", "cwd": str(tmp_path)}, tmp_path)
    assert out["ok"] and out.get("verified") is None and "unconfirmed" in out["data"]
    assert [c["checked"] for c in receipt["changed"]] == [False]
    assert "(0 checked)" in receipt["summary"]


@pytest.mark.parametrize("command,shell", [
    ("Get-Date", "powershell"),
    ("Get-ChildItem -Name", "powershell"),
    ("Get-Process | Sort-Object CPU | Select-Object -First 5", "powershell"),
    ("Get-Content notes.txt", "powershell"),
    ("Test-Path report.pdf", "powershell"),
    ("dir", "cmd"),
    ("type notes.txt", "cmd"),
    ("where python", "cmd"),
    ("ipconfig /all", "cmd"),
    ("systeminfo", "cmd"),
    ("tasklist", "cmd"),
])
def test_a_command_that_only_reads_is_its_own_answer(fake, tmp_path, command, shell):
    res = run({"command": command, "shell": shell, "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.ok and res.read_only, f"{command!r} only reads"
    assert res.verified is None
    held = _held_to_contract(REGISTRY["command.run"], "command.run", res)
    assert "unconfirmed" not in held.data
    assert skill_verdict(held.for_model() | {"status": "done"}) is None  # it changed nothing: no proof needed


def test_a_read_only_command_puts_no_change_on_the_receipt(fake, tmp_path):
    out, receipt = _through_runner({"command": "Get-Date", "cwd": str(tmp_path)}, tmp_path)
    assert out["ok"] and "unconfirmed" not in out.get("data", {})
    assert receipt["changed"] == [] and receipt["summary"] == "Nothing was changed."


@pytest.mark.parametrize("command,shell", [
    ("Get-ChildItem | Remove-Item", "powershell"),
    ("Set-Content a.txt hello", "powershell"),
    ("Get-Date > when.txt", "powershell"),
    ("Get-Content $path", "powershell"),
    ("Get-Content ~\\.ssh\\id_rsa", "powershell"),  # unsure: never counted as only reading
    ("type a.txt > b.txt", "cmd"),
    ("start notepad", "cmd"),
    ("dir & del x.txt", "cmd"),
    ("hostname newname", "cmd"),
    ("notepad.exe notes.txt", "powershell"),
])
def test_anything_else_is_not_counted_as_only_reading(fake, tmp_path, command, shell):
    res = run({"command": command, "shell": shell, "cwd": str(tmp_path)}, ctx(tmp_path))
    if res.ok:
        assert not res.read_only and res.verified is None


def test_a_check_that_shows_the_expected_text_confirms_the_change(fake, tmp_path):
    fake.outputs["Test-Path demo"] = _res(0, "True")
    res = run({"command": "New-Item -ItemType Directory demo", "check": "Test-Path demo", "expect": "True",
               "cwd": str(tmp_path)}, ctx(tmp_path))
    assert fake.calls == ["New-Item -ItemType Directory demo", "Test-Path demo"]  # the check runs after
    assert res.ok and res.verified is True and "True" in res.seen
    assert res.data["check"]["stdout"] == "True"


def test_a_check_without_the_expected_text_means_the_change_is_not_there(fake, tmp_path):
    fake.outputs["Test-Path demo"] = _res(0, "False")
    res = run({"command": "New-Item -ItemType Directory demo", "check": "Test-Path demo", "expect": "True",
               "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.verified is False
    held = _held_to_contract(REGISTRY["command.run"], "command.run", res)
    assert not held.ok and held.error == NOT_CHANGED_ERROR


def test_a_check_that_fails_is_no_proof_either(fake, tmp_path):
    fake.outputs["Test-Path demo"] = _res(1, "True")
    res = run({"command": "New-Item -ItemType Directory demo", "check": "Test-Path demo", "expect": "True",
               "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.verified is False


def test_a_check_without_expect_shows_its_output_but_proves_nothing(fake, tmp_path):
    fake.outputs["Get-ChildItem -Name"] = _res(0, "demo")
    res = run({"command": "New-Item -ItemType Directory demo", "check": "Get-ChildItem -Name",
               "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.ok and res.verified is None and res.data["check"]["stdout"] == "demo"


def test_through_the_runner_a_matched_check_marks_the_receipt_checked(fake, tmp_path):
    fake.outputs["Test-Path demo"] = _res(0, "True")
    out, receipt = _through_runner({"command": "New-Item -ItemType Directory demo", "check": "Test-Path demo",
                                    "expect": "True", "cwd": str(tmp_path)}, tmp_path)
    assert out["ok"] and out["verified"] is True
    assert [c["checked"] for c in receipt["changed"]] == [True]


def test_no_check_runs_after_a_command_that_failed(fake, tmp_path):
    fake.outputs["New-Item -ItemType Directory demo"] = _res(1)
    res = run({"command": "New-Item -ItemType Directory demo", "check": "Test-Path demo", "expect": "True",
               "cwd": str(tmp_path)}, ctx(tmp_path))
    assert not res.ok and fake.calls == ["New-Item -ItemType Directory demo"]


@pytest.mark.parametrize("check", ["Remove-Item demo", "Get-ChildItem | Remove-Item", "Set-Content x y",
                                   "Get-Content ~\\.ssh\\id_rsa"])
def test_a_check_must_only_read(fake, tmp_path, check):
    args = {"command": "New-Item -ItemType Directory demo", "check": check, "expect": "x", "cwd": str(tmp_path)}
    assert REGISTRY["command.run"].risk(args, ctx(tmp_path)).level == "deny"
    res = run(args, ctx(tmp_path))
    assert not res.ok and fake.calls == []  # nothing ran, not even the command


def test_a_quiet_read_only_command_with_a_quiet_check_still_runs_quietly(tmp_path):
    skill = REGISTRY["command.run"]
    assert skill.risk({"command": "Get-Date", "check": "Get-Date", "expect": "20"}, ctx(tmp_path, "quiet")).level \
        == "safe"
    # A check that reads a file asks in quiet mode (Get-Content is not a quiet command).
    assert skill.risk({"command": "Get-Date", "check": "Get-Content a.txt"}, ctx(tmp_path, "quiet")).level \
        == "confirm"


def test_the_confirmation_shows_the_check_too(tmp_path):
    risk = REGISTRY["command.run"].risk({"command": "New-Item -ItemType Directory demo", "check": "Test-Path demo",
                                         "expect": "True"}, ctx(tmp_path))
    assert risk.level == "confirm" and "Test-Path demo" in risk.reason


def test_the_schema_offers_check_and_expect():
    props = REGISTRY["command.run"].params["properties"]
    assert "check" in props and "expect" in props
    assert REGISTRY["command.run"].params["required"] == ["command"]
