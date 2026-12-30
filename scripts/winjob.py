"""Windows «job objects»: a group a process and everything it starts belong to, even after their parents ended (what a session is on
Linux). Used only by `procs`. Every function says when Windows refused; nothing here raises. Not imported outside Windows."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

CREATE_SUSPENDED = 0x00000004
KILL_ON_JOB_CLOSE = 0x00002000
_ACCOUNTING, _LIMITS = 1, 9                       # JobObjectBasicAccountingInformation, JobObjectExtendedLimitInformation


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("IoCounters", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _Accounting(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64), ("ThisPeriodTotalUserTime", ctypes.c_int64),
                ("ThisPeriodTotalKernelTime", ctypes.c_int64), ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]


def _function(library, name: str, result, *args):
    f = getattr(library, name)
    f.restype, f.argtypes = result, args
    return f


_K32, _NT = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("ntdll")
_create = _function(_K32, "CreateJobObjectW", wintypes.HANDLE, wintypes.LPVOID, wintypes.LPCWSTR)
_set = _function(_K32, "SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
_query = _function(_K32, "QueryInformationJobObject", wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID)
_assign = _function(_K32, "AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
_terminate = _function(_K32, "TerminateJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT)
_close = _function(_K32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
_resume = _function(_NT, "NtResumeProcess", ctypes.c_long, wintypes.HANDLE)


def create() -> "int | None":
    """A new job; Windows ends what is in it when this process ends, however it ends. None when it could not be made."""
    job = _create(None, None)
    if not job:
        return None
    limits = _Extended()
    limits.Basic.LimitFlags = KILL_ON_JOB_CLOSE
    if not _set(job, _LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)):
        _close(job)
        return None
    return job


def add(job: int, process: int) -> bool:
    return bool(_assign(job, process))


def resume(process: int) -> bool:
    """Let a process created with CREATE_SUSPENDED run."""
    return _resume(process) >= 0


def close(job: int) -> None:
    _close(job)


def end(job: int, wait_s: float) -> None:
    """End everything in the job, wait until it is gone (at most `wait_s`: only then are its files free) and close the job."""
    _terminate(job, 1)
    info, until = _Accounting(), time.monotonic() + wait_s
    while _query(job, _ACCOUNTING, ctypes.byref(info), ctypes.sizeof(info), None) and info.ActiveProcesses and time.monotonic() < until:
        time.sleep(0.02)
    _close(job)
