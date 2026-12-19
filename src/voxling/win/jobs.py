"""Windows Job Objects: a program and everything it starts, ended together.

``taskkill /T`` follows parent process ids, so it misses a program whose parent has already
exited (``cmd /c start ...``, a script that launches something and quits) and anything that
re-spawns itself. A Job Object holds every process started inside it, whatever the parent:

* The process starts suspended (``CREATE_SUSPENDED``), is put in a new job, and only then
  resumed, so nothing it starts can run before it is in the job.
* The job has ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` and no breakaway: when Voxling closes the
  handle, or quits or crashes (Windows closes it then), every process in the job ends. A program
  asking to break away (``CREATE_BREAKAWAY_FROM_JOB``) is refused by Windows.
* ``terminate()`` ends every process in the job at once (``TerminateJobObject``).

Voxling may itself run inside a job (the venv's launcher, an installer, a terminal). Windows 8
and later nest jobs, so the new job sits inside that one; when a parent job lets children
break away silently, the child simply is in no job until it joins ours.

When a job cannot be made or joined, ``popen_in_job`` starts the process normally and returns
``None`` for the job; the caller falls back to ``taskkill /T`` and the reason is logged.
"""
from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

log = logging.getLogger("voxling.win.jobs")

CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JobObjectBasicAccountingInformation = 1
_JobObjectBasicProcessIdList = 3
_JobObjectExtendedLimitInformation = 9
_PROCESS_SET_QUOTA, _PROCESS_TERMINATE, _PROCESS_SUSPEND_RESUME = 0x0100, 0x0001, 0x0800
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TH32CS_SNAPTHREAD, _THREAD_SUSPEND_RESUME = 0x00000004, 0x0002
_INVALID_HANDLE = wintypes.HANDLE(-1).value


class _BasicLimit(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOperationCount", "WriteOperationCount",
                                                     "OtherOperationCount", "ReadTransferCount",
                                                     "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimit), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _Accounting(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]


class _ThreadEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", wintypes.LONG),
                ("tpDeltaPri", wintypes.LONG), ("dwFlags", wintypes.DWORD)]


_k32: Any = None
_nt: Any = None


def _kernel32() -> Any:
    global _k32, _nt
    if _k32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        H, B, D = wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD
        for name, args, res in (
            ("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], H),
            ("SetInformationJobObject", [H, ctypes.c_int, ctypes.c_void_p, D], B),
            ("QueryInformationJobObject", [H, ctypes.c_int, ctypes.c_void_p, D, ctypes.POINTER(D)], B),
            ("AssignProcessToJobObject", [H, H], B),
            ("TerminateJobObject", [H, wintypes.UINT], B),
            ("CloseHandle", [H], B),
            ("OpenProcess", [D, B, D], H),
            ("OpenThread", [D, B, D], H),
            ("ResumeThread", [H], D),
            ("CreateToolhelp32Snapshot", [D, D], H),
            ("Thread32First", [H, ctypes.POINTER(_ThreadEntry)], B),
            ("Thread32Next", [H, ctypes.POINTER(_ThreadEntry)], B),
            ("IsProcessInJob", [H, H, ctypes.POINTER(B)], B),
            ("TerminateProcess", [H, wintypes.UINT], B),
        ):
            fn = getattr(k, name)
            fn.argtypes, fn.restype = args, res
        nt = ctypes.WinDLL("ntdll")
        nt.NtResumeProcess.argtypes, nt.NtResumeProcess.restype = [H], ctypes.c_long
        _k32, _nt = k, nt
    return _k32


class Job:
    """One Windows Job Object that ends its processes when closed."""

    def __init__(self, handle: int) -> None:
        self._handle: int | None = handle
        self._lock = threading.Lock()

    @classmethod
    def create(cls) -> "Job | None":
        """A new job with kill-on-close, or None (logged) when Windows refuses."""
        if sys.platform != "win32":
            return None
        try:
            k = _kernel32()
            handle = k.CreateJobObjectW(None, None)  # not inheritable: no child can keep the job alive
            if not handle:
                log.warning("could not create a job object (error %s)", ctypes.get_last_error())
                return None
            info = _ExtendedLimit()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k.SetInformationJobObject(handle, _JobObjectExtendedLimitInformation, ctypes.byref(info),
                                             ctypes.sizeof(info)):
                log.warning("could not set the job object's limits (error %s)", ctypes.get_last_error())
                k.CloseHandle(handle)
                return None
            return cls(handle)
        except (OSError, AttributeError) as exc:
            log.warning("job objects are not available: %s", type(exc).__name__)
            return None

    @property
    def closed(self) -> bool:
        return self._handle is None

    def assign(self, proc: subprocess.Popen) -> bool:
        k = _kernel32()
        with self._lock:
            if self._handle is None:
                return False
            own = getattr(proc, "_handle", None)  # Popen's own handle has every right
            handle = int(own) if own else k.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, proc.pid)
            if not handle:
                return False
            try:
                ok = bool(k.AssignProcessToJobObject(self._handle, handle))
                if not ok:
                    log.warning("could not put a process in its job object (error %s)", ctypes.get_last_error())
                return ok
            finally:
                if not own:
                    k.CloseHandle(handle)

    def terminate(self, exit_code: int = 1) -> bool:
        """End every process in the job now."""
        with self._lock:
            if self._handle is None:
                return False
            return bool(_kernel32().TerminateJobObject(self._handle, exit_code))

    def end_all(self, wait_s: float = 2.0) -> int:
        """End every process in the job and make sure they ended; returns how many still run.

        ``TerminateJobObject`` first, then the job is asked (``ActiveProcesses``) for up to ``wait_s``. What
        is still there is ended one by one, by the process ids the job lists, each checked to be in this
        job first (``_kill_pid``), so nothing else is ever touched. 0: the job is empty."""
        self.terminate()
        if self._settled(wait_s):
            return 0
        for pid in self.pids():
            self._kill_pid(pid)
        if self._settled(0.5):
            return 0
        left = self.active()
        if left:
            log.warning("%d processes of a job were still running after it was ended", left)
        return left

    def _settled(self, wait_s: float) -> bool:
        deadline = time.monotonic() + wait_s
        while True:
            if self.active() == 0:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def _kill_pid(self, pid: int) -> bool:
        """End one process, only when Windows says it is in this job (a listed id may have been reused)."""
        k = _kernel32()
        with self._lock:
            if self._handle is None:
                return False
            handle = k.OpenProcess(_PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                inside = wintypes.BOOL(False)
                if not k.IsProcessInJob(handle, self._handle, ctypes.byref(inside)) or not inside.value:
                    return False
                return bool(k.TerminateProcess(handle, 1))
            finally:
                k.CloseHandle(handle)

    def has_visible_window(self) -> bool:
        """Does a process of the job show a window the user can see (a program opened on purpose)?"""
        return bool(visible_window_pids(set(self.pids())))

    def close(self) -> None:
        """Close the handle: whatever still runs in the job ends (kill on close)."""
        with self._lock:
            handle, self._handle = self._handle, None
        if handle is not None:
            _kernel32().CloseHandle(handle)

    def active(self) -> int:
        """How many processes in the job are still running (0 once closed)."""
        with self._lock:
            if self._handle is None:
                return 0
            info = _Accounting()
            if not _kernel32().QueryInformationJobObject(self._handle, _JobObjectBasicAccountingInformation,
                                                         ctypes.byref(info), ctypes.sizeof(info), None):
                return 0
            return int(info.ActiveProcesses)

    def pids(self) -> list[int]:
        with self._lock:
            if self._handle is None:
                return []
            n = 256

            class _List(ctypes.Structure):
                _fields_ = [("Assigned", wintypes.DWORD), ("InList", wintypes.DWORD),
                            ("Ids", ctypes.c_size_t * n)]

            info = _List()
            _kernel32().QueryInformationJobObject(self._handle, _JobObjectBasicProcessIdList, ctypes.byref(info),
                                                  ctypes.sizeof(info), None)
            return [int(info.Ids[i]) for i in range(min(info.InList, n))]

    def __del__(self) -> None:  # pragma: no cover - a safety net; owners close explicitly
        try:
            self.close()
        except Exception:
            pass


_user = None


def visible_window_pids(pids: set[int]) -> set[int]:
    """The ids among ``pids`` that own a visible top-level window."""
    global _user
    if not pids or sys.platform != "win32":
        return set()
    try:
        if _user is None:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
            u.IsWindowVisible.argtypes = [wintypes.HWND]
            u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            _user = u
        found: set[int] = set()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def collect(hwnd, _):
            pid = wintypes.DWORD(0)
            _user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids and _user.IsWindowVisible(hwnd):
                found.add(int(pid.value))
            return True

        _user.EnumWindows(collect, 0)
        return found
    except (OSError, AttributeError):
        return set()


def _resume(proc: subprocess.Popen) -> bool:
    """Resume a process started with CREATE_SUSPENDED (Popen keeps no thread handle)."""
    k = _kernel32()
    own = getattr(proc, "_handle", None)
    if own and _nt.NtResumeProcess(int(own)) == 0:
        return True
    snap = k.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if not snap or snap == _INVALID_HANDLE:
        return False
    resumed = False
    try:
        entry = _ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = k.Thread32First(snap, ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == proc.pid:
                th = k.OpenThread(_THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if th:
                    resumed = k.ResumeThread(th) != 0xFFFFFFFF or resumed
                    k.CloseHandle(th)
            more = k.Thread32Next(snap, ctypes.byref(entry))
    finally:
        k.CloseHandle(snap)
    return resumed


def popen_in_job(args: Any, **kwargs: Any) -> tuple[subprocess.Popen, Job | None]:
    """``subprocess.Popen`` with the new process (and all it starts) in a kill-on-close job.

    Returns the process and its job; the job is None when one could not be made or joined
    (logged), and the caller must then end the process tree some other way."""
    flags = int(kwargs.pop("creationflags", 0) or 0)
    job = Job.create()
    if job is None:
        log.warning("running a process without a job object; taskkill is the fallback")
        return subprocess.Popen(args, creationflags=flags, **kwargs), None
    try:
        proc = subprocess.Popen(args, creationflags=flags | CREATE_SUSPENDED, **kwargs)
    except BaseException:
        job.close()
        raise
    joined = job.assign(proc)
    if not _resume(proc):
        log.warning("a suspended process could not be resumed (error %s); ending it", ctypes.get_last_error())
        if joined:
            job.terminate()
        job.close()
        try:
            proc.kill()
        except OSError:
            pass
        proc.wait()
        raise OSError("the process could not be resumed")
    if not joined:
        job.close()
        log.warning("running a process without a job object; taskkill is the fallback")
        return proc, None
    return proc, job


# Jobs of commands that finished while something they started still runs ("Start-Process notepad"):
# kept open so those programs live on, and end when Voxling quits (Windows closes the handles then).
_lingering: list[Job] = []
_lingering_lock = threading.Lock()


def keep_until_quit(job: Job) -> None:
    """Hold ``job`` open while its processes run; drop jobs whose processes have all ended."""
    with _lingering_lock:
        for old in [j for j in _lingering if j.active() == 0]:
            _lingering.remove(old)
            old.close()
        if job.active() == 0:
            job.close()
        else:
            _lingering.append(job)


def run_in_job(args: list[str], *, timeout: float, **kwargs: Any) -> tuple[int, bytes, bytes]:
    """``subprocess.run(args, capture_output=True, timeout=...)`` where a timeout ends the
    program and everything it started. Raises ``subprocess.TimeoutExpired`` like ``run``."""
    kwargs.setdefault("stdout", subprocess.PIPE)
    kwargs.setdefault("stderr", subprocess.PIPE)
    proc, job = popen_in_job(args, **kwargs)
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if job is not None:
                job.terminate()
            proc.kill()
            proc.communicate()
            raise
        return proc.returncode, out or b"", err or b""
    finally:
        if job is not None:
            job.close()  # a helper's leftovers end with it
        if proc.poll() is None:
            proc.kill()
