"""Every program a command starts ends with it: on a timeout, on a stop, and when Voxling quits.

An outside audit found a program that outlived a command's timeout: ``taskkill /T`` follows
parent ids, so a grandchild whose parent had already exited (an orphan), or one started
detached, was missed. Commands now run in a Windows Job Object (``voxling.win.jobs``).

The programs started here are this test's own: a small Python script that writes its process
id to a file in ``tmp_path`` and sleeps, started detached by a second script that then exits
(or keeps running). Nothing shows a window; every process left over is ended at teardown.
"""
from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import site
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

import pytest

from voxling.skills import command as cm
from voxling.skills import system
from voxling.skills.base import SkillContext

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")

CREATE_NO_WINDOW = 0x08000000
# The real interpreter, not the venv's launcher: one process per script, so the ids are exact.
PY = getattr(sys, "_base_executable", None) or sys.executable

_GRANDCHILD = """\
import os, sys, time
with open(sys.argv[1], "w") as f:
    f.write(str(os.getpid()))
time.sleep(60)
"""

# Starts the grandchild detached (breaking away from any job when Windows allows it, which is
# what a program escaping on purpose would try), then exits or keeps running.
_MIDDLE = """\
import subprocess, sys, time
DETACHED, GROUP, BREAKAWAY = 0x00000008, 0x00000200, 0x01000000
args = [sys.executable, "-I", sys.argv[1], sys.argv[2]]
try:
    subprocess.Popen(args, creationflags=DETACHED | GROUP | BREAKAWAY, close_fds=True)
except OSError:
    subprocess.Popen(args, creationflags=DETACHED | GROUP, close_fds=True)
if sys.argv[3] == "sleep":
    time.sleep(30)
"""

_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if sys.platform == "win32" else None
if _k32 is not None:
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

_SYNCHRONIZE, _QUERY, _TERMINATE = 0x00100000, 0x1000, 0x0001


def alive(pid: int) -> bool:
    h = _k32.OpenProcess(_SYNCHRONIZE | _QUERY, False, pid)
    if not h:
        return False
    try:
        return _k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: still running
    finally:
        _k32.CloseHandle(h)


def gone_within(pid: int, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.05)
    return not alive(pid)


class Scripts:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.grandchild = folder / "grandchild.py"
        self.middle = folder / "middle.py"
        self.grandchild.write_text(_GRANDCHILD, encoding="utf-8")
        self.middle.write_text(_MIDDLE, encoding="utf-8")
        self.pid_file = folder / "grandchild.pid"
        self.pids: list[int] = []

    def grandchild_pid(self, wait: float = 15.0) -> int:
        end = time.monotonic() + wait
        while time.monotonic() < end:
            try:
                text = self.pid_file.read_text(encoding="utf-8").strip()
            except OSError:
                text = ""
            if text:
                pid = int(text)
                self.pids.append(pid)
                return pid
            time.sleep(0.05)
        raise AssertionError("the grandchild never started")

    def powershell(self, then: str = "exit", after: str = "Start-Sleep -Seconds 30") -> str:
        line = f"& '{PY}' -I '{self.middle}' '{self.grandchild}' '{self.pid_file}' {then}"
        return f"{line}; {after}" if after else line

    def started_on_purpose(self) -> str:
        """The grandchild started with Start-Process on the command's own hidden console: a program the
        command was asked to start, so it keeps running after the command (audit M3)."""
        return (f"Start-Process -NoNewWindow -FilePath '{PY}' "
                f"-ArgumentList '-I \"{self.grandchild}\" \"{self.pid_file}\"'")

    def cleanup(self) -> None:
        for pid in self.pids:  # only this test's own processes, and only if a test failed
            h = _k32.OpenProcess(_TERMINATE, False, pid)
            if h:
                _k32.TerminateProcess(h, 1)
                _k32.CloseHandle(h)


@pytest.fixture
def scripts(tmp_path):
    s = Scripts(tmp_path)
    yield s
    s.cleanup()


def ctx(home) -> SkillContext:
    return SkillContext(settings=SimpleNamespace(command_policy="ask"), home=home)


def run(args, context):
    return asyncio.run(cm._run(args, context))


# --------------------------------------------------------------------------- timeout


def test_timeout_ends_a_grandchild_whose_parent_already_exited(scripts, tmp_path):
    res = run({"command": scripts.powershell(), "timeout_s": 3, "cwd": str(tmp_path)}, ctx(tmp_path))
    assert not res.ok and res.data["timed_out"] and not res.data["stopped"]
    assert gone_within(scripts.grandchild_pid(), 2.0), "a program the command started outlived the timeout"


def test_timeout_ends_a_program_started_with_start_b(scripts, tmp_path):
    # The audit's case: Command Prompt's "start /b" from a cmd that exits at once.
    line = (f'cmd /c start "" /b "{PY}" -I "{scripts.grandchild}" "{scripts.pid_file}"'
            " & ping -n 30 127.0.0.1 >nul")
    res = run({"command": line, "shell": "cmd", "timeout_s": 3, "cwd": str(tmp_path)}, ctx(tmp_path))
    assert not res.ok and res.data["timed_out"]
    assert gone_within(scripts.grandchild_pid(), 2.0)


# --------------------------------------------------------------------------- stop


def test_stop_ends_the_whole_command_within_a_second(scripts, tmp_path):
    stop = threading.Event()
    out: dict = {}

    def go():
        out["res"] = cm.run_command(scripts.powershell(), "powershell", str(tmp_path), 60, stop)
        out["at"] = time.monotonic()

    t = threading.Thread(target=go, daemon=True)
    t.start()
    pid = scripts.grandchild_pid()
    asked = time.monotonic()
    stop.set()
    t.join(10)
    assert "res" in out
    assert out["at"] - asked < 1.5, "stopping took too long"
    assert out["res"]["stopped"] and not out["res"]["timed_out"]
    assert gone_within(pid, 1.0)


def test_cancelling_the_call_ends_the_command(scripts, tmp_path):
    # Esc twice and the conversation ending cancel the call; the thread must still end everything.
    async def main():
        task = asyncio.create_task(cm._run({"command": scripts.powershell(), "timeout_s": 60,
                                            "cwd": str(tmp_path)}, ctx(tmp_path)))
        pid = await asyncio.to_thread(scripts.grandchild_pid)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return pid

    pid = asyncio.run(main())
    assert gone_within(pid, 1.5)


def test_a_stopped_result_says_stopped(monkeypatch, tmp_path):
    fake = {"exit_code": 1, "stdout": "", "stderr": "", "stdout_truncated": False, "stderr_truncated": False,
            "timed_out": False, "stopped": True, "seconds": 0.4}
    monkeypatch.setattr(cm, "run_command", lambda *a, **k: dict(fake))
    res = run({"command": "Start-Sleep 30", "cwd": str(tmp_path)}, ctx(tmp_path))
    assert not res.ok and "stopped" in res.summary and "exit code" not in res.summary
    assert res.data["stopped"] and "stopped" in res.error.lower()


# --------------------------------------------------------------------------- Voxling quitting

_STAND_IN = """\
import ctypes, sys
from ctypes import wintypes
if sys.argv[3] == "nested":  # Voxling itself already runs inside a job
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    outer = k.CreateJobObjectW(None, None)
    assert outer and k.AssignProcessToJobObject(outer, k.GetCurrentProcess()), ctypes.get_last_error()
from voxling.skills.command import run_command
res = run_command(sys.argv[1], "powershell", sys.argv[2], 30)
print("exit", res["exit_code"], res["timed_out"], res["stopped"], flush=True)
import os, time
# Voxling runs on until the program the command started is up (it wrote its id); then it quits.
end = time.monotonic() + 15
while time.monotonic() < end:
    if os.path.exists(sys.argv[4]) and os.path.getsize(sys.argv[4]):
        break
    time.sleep(0.05)
"""


@pytest.mark.parametrize("where", ["alone", "nested"])
def test_quitting_voxling_ends_what_a_finished_command_left_running(scripts, tmp_path, where):
    stand_in = tmp_path / "stand_in.py"
    stand_in.write_text(_STAND_IN, encoding="utf-8")
    # The real interpreter, not the venv's python.exe: that launcher keeps its child in a job of its
    # own that ends everything when it exits, which would hide what Voxling itself does.
    src = str(Path(cm.__file__).resolve().parents[2])
    path = os.pathsep.join([src, *site.getsitepackages()])
    env = dict(os.environ, PYTHONPATH=path, VOXLING_HOME=str(tmp_path / "home"))
    command = scripts.started_on_purpose()  # the command ends at once; the program it started lives on
    out = subprocess.run([PY, str(stand_in), command, str(tmp_path), where, str(scripts.pid_file)], capture_output=True,
                         text=True, timeout=60, env=env, creationflags=CREATE_NO_WINDOW)
    assert out.returncode == 0, out.stderr
    assert "exit 0 False False" in out.stdout
    assert gone_within(scripts.grandchild_pid(), 3.0), "a program a command started outlived Voxling"


def test_a_finished_commands_program_lives_on_while_voxling_runs(scripts, tmp_path):
    # "Start-Process notepad" must still open Notepad: only a timeout, a stop or quitting ends it.
    res = run({"command": scripts.started_on_purpose(), "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.ok and res.data["left_open"] >= 1
    pid = scripts.grandchild_pid()
    time.sleep(0.5)
    assert alive(pid)


def test_a_hidden_program_a_finished_command_left_behind_is_closed(scripts, tmp_path):
    # Audit M3: a detached, hidden helper the command did not start on purpose ends with the command.
    res = run({"command": scripts.powershell(after=""), "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.ok
    pid = scripts.grandchild_pid()
    assert gone_within(pid, 1.0), "a hidden program a finished command left behind kept running"
    assert res.data.get("closed_background", 0) >= 1 and "left_open" not in res.data


# --------------------------------------------------------------------------- other paths


def test_run_hidden_timeout_ends_what_the_tool_started(scripts):
    with pytest.raises(subprocess.TimeoutExpired):
        system.run_hidden([PY, "-I", str(scripts.middle), str(scripts.grandchild), str(scripts.pid_file), "sleep"],
                          timeout=3)
    assert gone_within(scripts.grandchild_pid(), 2.0)


def test_without_a_job_the_old_taskkill_is_the_fallback_and_says_so(monkeypatch, tmp_path, caplog):
    from voxling.win import jobs

    monkeypatch.setattr(jobs.Job, "create", classmethod(lambda cls: None))
    killed: list[int] = []
    real = cm._kill_tree
    monkeypatch.setattr(cm, "_kill_tree", lambda proc: (killed.append(proc.pid), real(proc)))
    caplog.set_level(logging.WARNING)
    res = run({"command": "Start-Sleep -Seconds 20", "timeout_s": 2, "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.data["timed_out"] and killed
    assert "without a job object; taskkill is the fallback" in caplog.text
    res = run({"command": "Get-Date", "cwd": str(tmp_path)}, ctx(tmp_path))
    assert res.ok


def test_job_lists_and_ends_its_processes(tmp_path):
    from voxling.win import jobs

    proc, job = jobs.popen_in_job([PY, "-I", "-c", "import time; time.sleep(30)"], creationflags=CREATE_NO_WINDOW,
                                  stdin=subprocess.DEVNULL)
    try:
        assert job is not None
        assert proc.pid in job.pids() and job.active() == 1
        job.terminate()
        proc.wait(2)
        assert job.active() == 0
    finally:
        if job is not None:
            job.close()
        if proc.poll() is None:
            proc.kill()
