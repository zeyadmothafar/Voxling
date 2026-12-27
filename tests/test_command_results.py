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

from voxling.brain import receipt as R
from voxling.brain.evidence import skill_verdict
from voxling.core.config import Settings
from voxling.skills import command as cm
from voxling.skills.base import REGISTRY, SkillContext, SkillResult
from voxling.skills.runner import NOT_CHANGED_ERROR, SkillRunner, _held_to_contract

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


# --------------------------------------------------------------------------- M2: a timeout or a stop empties the job

from voxling.win import jobs  # noqa: E402


class StandInJob(jobs.Job):
    """A job with no Windows handle: ``active`` follows a script, ``_kill_pid`` is recorded."""

    def __init__(self, active=(0,), pids=(11, 12), kill_ends=True, visible=(False,), term_ends=False) -> None:
        super().__init__(0)
        self._active = list(active)
        self._pids = list(pids)
        self.kill_ends = kill_ends
        self.term_ends = term_ends
        self._visible = list(visible)
        self.terminated = 0
        self.killed: list[int] = []
        self.closed_it = False

    def terminate(self, exit_code: int = 1) -> bool:
        self.terminated += 1
        return True

    def active(self) -> int:
        if (self.killed and self.kill_ends) or (self.terminated and self.term_ends):
            return 0
        return self._active.pop(0) if len(self._active) > 1 else self._active[0]

    def pids(self) -> list[int]:
        return [] if self.closed_it else list(self._pids)

    def _kill_pid(self, pid: int) -> bool:
        self.killed.append(pid)
        return True

    def has_visible_window(self) -> bool:
        return self._visible.pop(0) if len(self._visible) > 1 else self._visible[0]

    def close(self) -> None:
        self.closed_it = True
        self._handle = None


def test_ending_a_job_that_empties_at_once_kills_nothing_by_id():
    job = StandInJob(active=(0,))
    assert job.end_all(wait_s=0.3) == 0
    assert job.terminated == 1 and job.killed == []


def test_ending_a_job_waits_while_it_empties():
    job = StandInJob(active=(2, 1, 1, 0))
    assert job.end_all(wait_s=2.0) == 0 and job.killed == []


def test_what_stays_in_the_job_is_ended_by_the_ids_the_job_lists():
    job = StandInJob(active=(2,), pids=(41, 42))
    started = time.monotonic()
    assert job.end_all(wait_s=0.3) == 0
    assert time.monotonic() - started < 2.0
    assert job.killed == [41, 42]


def test_programs_that_cannot_be_ended_are_counted():
    job = StandInJob(active=(2,), pids=(41, 42), kill_ends=False)
    assert job.end_all(wait_s=0.2) == 2


def test_a_timeout_that_left_programs_running_says_so(fake, tmp_path):
    fake.outputs["Start-Sleep 99"] = _res(1, timed_out=True, still_running=2)
    res = run({"command": "Start-Sleep 99", "timeout_s": 2, "cwd": str(tmp_path)}, ctx(tmp_path))
    assert not res.ok and res.data["still_running"] == 2
    assert "2 programs it started are still running" in res.summary


def test_a_stop_that_left_a_program_running_says_so(fake, tmp_path):
    fake.outputs["Start-Sleep 99"] = _res(1, stopped=True, still_running=1)
    res = run({"command": "Start-Sleep 99", "cwd": str(tmp_path)}, ctx(tmp_path))
    assert not res.ok and "1 program it started is still running" in res.summary


def test_when_everything_closed_nothing_extra_is_said(fake, tmp_path):
    fake.outputs["Start-Sleep 99"] = _res(1, timed_out=True)
    res = run({"command": "Start-Sleep 99", "timeout_s": 2, "cwd": str(tmp_path)}, ctx(tmp_path))
    assert "still running" not in res.summary and "still_running" not in res.data
    out, receipt = _through_runner({"command": "Start-Sleep 99", "timeout_s": 2, "cwd": str(tmp_path)}, tmp_path)
    assert receipt["not_done"] and "still_running" not in receipt["not_done"][0]


def test_the_receipt_says_how_many_programs_are_still_running(fake, tmp_path):
    fake.outputs["Start-Sleep 99"] = _res(1, timed_out=True, still_running=3)
    out, receipt = _through_runner({"command": "Start-Sleep 99", "timeout_s": 2, "cwd": str(tmp_path)}, tmp_path)
    assert receipt["not_done"][0]["still_running"] == 3


def test_the_receipt_view_shows_the_programs_still_running(qapp_offscreen):
    from voxling.ui.receipt_view import ReceiptView

    view = ReceiptView()
    view.set_receipt({"changed": [], "not_done": [{"text": "Run a command", "why": "It took too long.",
                                                   "still_running": 2}], "would": [], "where": []})
    assert any("2 programs it started are still running" in t for t in view.texts())


@pytest.fixture
def qapp_offscreen():
    from PySide6.QtWidgets import QApplication

    yield QApplication.instance() or QApplication([])


@windows_only
def test_run_command_reports_what_a_timeout_could_not_end(monkeypatch, tmp_path):
    real = jobs.Job.end_all
    asked: list[float] = []

    def stubborn(self, wait_s: float = 2.0):
        asked.append(wait_s)
        real(self, wait_s)  # everything really ends
        return 2  # as if two programs would not

    monkeypatch.setattr(jobs.Job, "end_all", stubborn)
    res = cm.run_command("Start-Sleep -Seconds 20", "powershell", str(tmp_path), 1.5)
    assert res["timed_out"] and res["still_running"] == 2 and asked


@windows_only
def test_a_real_job_is_empty_after_ending_it(tmp_path):
    import subprocess

    py = getattr(sys, "_base_executable", None) or sys.executable
    proc, job = jobs.popen_in_job([py, "-I", "-c", "import time; time.sleep(30)"], creationflags=cm.CREATE_NO_WINDOW,
                                  stdin=subprocess.DEVNULL)
    try:
        assert job is not None and job.active() == 1
        assert job.end_all() == 0 and job.active() == 0
        proc.wait(2)
    finally:
        if job is not None:
            job.close()
        if proc.poll() is None:
            proc.kill()


@windows_only
def test_ending_by_id_never_touches_a_process_outside_the_job(tmp_path):
    import subprocess

    py = getattr(sys, "_base_executable", None) or sys.executable
    outside = subprocess.Popen([py, "-I", "-c", "import time; time.sleep(30)"], creationflags=cm.CREATE_NO_WINDOW,
                               stdin=subprocess.DEVNULL)
    job = jobs.Job.create()
    try:
        assert job is not None
        assert job._kill_pid(outside.pid) is False
        time.sleep(0.2)
        assert outside.poll() is None, "a process that is not in the job was ended"
    finally:
        if job is not None:
            job.close()
        outside.kill()
        outside.wait(5)


# --------------------------------------------------------------------------- M3: what a finished command leaves


@pytest.fixture
def kept(monkeypatch):
    jobs_kept: list = []
    monkeypatch.setattr(cm, "keep_until_quit", jobs_kept.append)
    monkeypatch.setattr(cm, "WINDOW_WAIT_S", 0.3)
    return jobs_kept


def test_nothing_left_running_closes_the_job_and_says_nothing(kept):
    job = StandInJob(active=(0,))
    assert cm.settle_leftovers(job, "New-Item demo", "powershell") == {}
    assert job.closed_it and kept == [] and job.terminated == 0


def test_a_window_the_user_can_see_stays_open_and_is_counted(kept):
    job = StandInJob(active=(1,), visible=(True,))
    assert cm.settle_leftovers(job, "notepad.exe notes.txt", "powershell") == {"left_open": 1}
    assert kept == [job] and job.terminated == 0 and not job.closed_it


def test_a_window_that_shows_a_moment_later_still_counts(kept):
    job = StandInJob(active=(1,), visible=(False, False, True))
    assert cm.settle_leftovers(job, "notepad.exe notes.txt", "powershell") == {"left_open": 1}
    assert kept == [job]


def test_hidden_background_programs_are_closed_when_the_command_finishes(kept):
    job = StandInJob(active=(2,), visible=(False,), term_ends=True)
    out = cm.settle_leftovers(job, "& .\\build.ps1", "powershell")
    assert out == {"closed_background": 2}
    assert kept == [] and job.terminated == 1 and job.closed_it


def test_hidden_programs_that_would_not_close_are_said(kept):
    job = StandInJob(active=(2,), visible=(False,), kill_ends=False)
    out = cm.settle_leftovers(job, "& .\\build.ps1", "powershell")
    assert out == {"still_running": 2} and job.closed_it


@pytest.mark.parametrize("command,shell", [
    ("Start-Process python -ArgumentList server.py -WindowStyle Hidden", "powershell"),
    ("saps notepad", "powershell"),
    ("start notepad", "powershell"),
    ('start "" /b server.exe', "cmd"),
    ("Invoke-Item report.pdf", "powershell"),
])
def test_a_program_started_on_purpose_keeps_running_even_hidden(kept, command, shell):
    job = StandInJob(active=(1,), visible=(False,))
    assert cm.settle_leftovers(job, command, shell) == {"left_open": 1}
    assert kept == [job] and job.terminated == 0


@pytest.mark.parametrize("command", ["Start-Sleep 1; & .\\tool.exe", "Write-Output 'restart'", "Start-BitsTransfer x"])
def test_start_inside_another_word_is_not_starting_a_program(kept, command):
    job = StandInJob(active=(1,), visible=(False,))
    assert "left_open" not in cm.settle_leftovers(job, command, "powershell")


def test_the_result_and_receipt_say_what_was_left_open(fake, tmp_path):
    fake.outputs["notepad.exe notes.txt"] = _res(0, left_open=1)
    res = run({"command": "notepad.exe notes.txt", "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.ok and res.data["left_open"] == 1
    assert "left 1 program it started open" in res.summary and "Voxling quits" in res.summary
    out, receipt = _through_runner({"command": "notepad.exe notes.txt", "cwd": str(tmp_path)}, tmp_path)
    assert receipt["changed"][0]["left_open"] == 1


def test_closed_background_programs_are_told_to_the_model_but_not_on_the_receipt(fake, tmp_path):
    fake.outputs["& .\\build.ps1"] = _res(0, closed_background=2)
    res = run({"command": "& .\\build.ps1", "cwd": str(tmp_path)}, ctx(tmp_path))
    assert "closed 2 hidden programs" in res.summary
    out, receipt = _through_runner({"command": "& .\\build.ps1", "cwd": str(tmp_path)}, tmp_path)
    assert set(receipt["changed"][0]) == {"text", "checked", "undo"}


def test_the_receipt_view_shows_what_was_left_open(qapp_offscreen):
    from voxling.ui.receipt_view import ReceiptView

    view = ReceiptView()
    view.set_receipt({"changed": [{"text": "Run a command", "checked": False, "undo": False, "left_open": 1}],
                      "not_done": [], "would": [], "where": []})
    assert any("Left open: 1 program it started" in t for t in view.texts())


def test_run_command_settles_leftovers_only_when_it_finished_on_its_own(monkeypatch, tmp_path):
    if sys.platform != "win32":
        pytest.skip("needs Windows")
    seen: list[str] = []

    def spy(job, command, shell):
        seen.append(command)
        job.close()
        return {"left_open": 1}

    monkeypatch.setattr(cm, "settle_leftovers", spy)
    res = cm.run_command("Get-Date", "powershell", str(tmp_path), 20)
    assert seen == ["Get-Date"] and res["left_open"] == 1
    res = cm.run_command("Start-Sleep 20", "powershell", str(tmp_path), 1.5)
    assert res["timed_out"] and seen == ["Get-Date"] and "left_open" not in res


def test_the_childs_environment_names_the_exe_path_setting_once(monkeypatch):
    # Two names that differ only in case make PowerShell's Start-Process fail ("Item has already been added").
    monkeypatch.setenv("NODEFAULTCURRENTDIRECTORYINEXEPATH", "1")
    env = cm._child_environment()
    assert [k for k in env if k.upper() == "NODEFAULTCURRENTDIRECTORYINEXEPATH"] == ["NoDefaultCurrentDirectoryInExePath"]


@windows_only
def test_start_process_works_from_a_command(tmp_path, monkeypatch):
    monkeypatch.setenv("NODEFAULTCURRENTDIRECTORYINEXEPATH", "1")
    # The child lives about a second: Windows PowerShell's "Start-Process -Wait" fails by itself ("the process
    # has exited") when the program is gone before it starts to wait, which is not what this test is about.
    res = cm.run_command(
        "Start-Process -NoNewWindow -Wait -FilePath cmd.exe -ArgumentList '/c ping -n 2 127.0.0.1 >nul & exit 0'",
        "powershell", str(tmp_path), 30)
    assert res["exit_code"] == 0, res["stderr"]
