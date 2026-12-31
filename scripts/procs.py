"""The processes the server starts for itself (the junction test, the verification of an install, the code analysis): ending one with
everything it started, telling it from another process that got the same pid, and the environment it may see."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

if os.name == "nt":
    import winjob

LINUX = sys.platform.startswith("linux")
# what a service manager sets for the server itself: a suite that sees them may behave as if it were the service
SERVICE_VARS = ("INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID", "MANAGERPID", "NOTIFY_SOCKET", "MEMORY_PRESSURE_WATCH", "MEMORY_PRESSURE_WRITE")


def proc_stat(pid) -> list:
    """The fields of /proc/<pid>/stat after the name (which may hold spaces and parentheses); [] when it cannot be read."""
    try:
        with open(f"/proc/{int(pid)}/stat", "rb") as f:
            stat = f.read()
        return stat[stat.rindex(b")") + 2:].decode("ascii").split()
    except (OSError, ValueError, TypeError):
        return []


def process_start(pid) -> "str | None":
    """When a process started, which with its pid identifies it (a pid alone is reused). None without /proc, for a process that
    does not exist and for one that has ended and only waits for its parent."""
    f = proc_stat(pid) if LINUX else []
    return f[19] if len(f) > 19 and f[0] != "Z" else None           # field 22 of the file; the name was the 2nd


def group_alive(pid: int) -> bool:
    if LINUX:
        for p in os.listdir("/proc"):
            f = proc_stat(p) if p.isdigit() else []
            if len(f) > 2 and f[2] == str(pid) and f[0] != "Z":
                return True
        return False
    try:
        os.killpg(pid, 0)
        return True
    except OSError:
        return False


def signal_group(pid: int, sig) -> None:
    try:
        os.killpg(pid, sig)
    except OSError:
        pass


_JOBS = {}              # Windows: pid -> its job; None once that job was ended
WINDOWS_WAIT_S = 5      # Windows has no polite way: this is only how long to wait until it is gone


def start_group(argv: list, **kw) -> subprocess.Popen:
    """Start a process in a group of its own, which `kill_group(pid)` ends whole, also what outlived its parent. On Windows the group is
    a job: always call `kill_group` at the end, or it stays open."""
    if os.name != "nt":
        return subprocess.Popen(argv, start_new_session=True, **kw)
    job = winjob.create()
    try:                                                     # suspended: nothing can be started before it is in the job
        proc = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | winjob.CREATE_SUSPENDED, **kw)
    except BaseException:
        if job:
            winjob.close(job)
        raise
    _JOBS.pop(proc.pid, None)
    if job and winjob.add(job, int(proc._handle)):
        _JOBS[proc.pid] = job
    elif job:                                                # then `kill_group` ends what it finds by following the parents
        winjob.close(job)
    if not winjob.resume(int(proc._handle)):
        kill_group(proc.pid, 0)
        raise OSError("the process could not be started")
    return proc


def kill_group(pid: int, after_s: float) -> None:
    """End a process started in its own session and everything it started there: politely, then for good."""
    if os.name == "nt":
        if pid in _JOBS:
            job, _JOBS[pid] = _JOBS[pid], None
            if job:
                winjob.end(job, max(after_s, WINDOWS_WAIT_S))
            return
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return
    if not group_alive(pid):
        return
    signal_group(pid, signal.SIGTERM)
    end = time.monotonic() + after_s
    while time.monotonic() < end:
        if not group_alive(pid):
            return
        time.sleep(0.05)
    signal_group(pid, signal.SIGKILL)
    end = time.monotonic() + after_s
    while group_alive(pid) and time.monotonic() < end:
        time.sleep(0.05)


def clean_env(env=None) -> dict:
    """The server's environment without what belongs to the service or to the Chief."""
    return {k: v for k, v in (os.environ if env is None else env).items() if k.upper() not in SERVICE_VARS and not k.upper().startswith("CHIEF_")}


def owner_alive(rec: dict) -> bool:
    """Is the server that started this run (`owner`, `owner_start`) still running? False when it cannot be told (no /proc)."""
    start = rec.get("owner_start")
    return bool(start) and process_start(rec.get("owner")) == start


def end_left(rec: dict, after_s: float) -> bool:
    """End what a previous server left running (`pid`, `pid_start`), only if it is that very process. True when it was ended."""
    pid, start = rec.get("pid"), rec.get("pid_start")
    if not pid or not start or process_start(pid) != start:
        return False
    kill_group(int(pid), after_s)
    return True
