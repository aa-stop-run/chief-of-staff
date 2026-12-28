"""Processes the Chief started: ending one with everything it started, and telling it from another with the same pid."""
import os
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import procs  # noqa: E402

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
PARENT = """
    import subprocess, sys, time
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print(child.pid, flush=True)
    time.sleep(60)
"""


@pytest.fixture
def family():
    """A process in a session of its own, with a child: (parent, the child's pid)."""
    p = subprocess.Popen([sys.executable, "-c", textwrap.dedent(PARENT)], stdout=subprocess.PIPE, text=True, start_new_session=True)
    child = int(p.stdout.readline())
    yield p, child
    procs.kill_group(p.pid, 0)
    p.wait(5)
    p.stdout.close()


@LINUX
def test_owner_alive_needs_pid_and_start_time():
    mine = procs.process_start(os.getpid())
    assert mine and procs.owner_alive({"owner": os.getpid(), "owner_start": mine}) is True
    assert procs.owner_alive({"owner": os.getpid(), "owner_start": "1"}) is False
    assert procs.owner_alive({"owner": os.getpid(), "owner_start": ""}) is False
    assert procs.owner_alive({}) is False


@LINUX
def test_a_reused_pid_is_never_killed(family):
    p, child = family
    assert procs.end_left({"pid": p.pid, "pid_start": "1"}, 1) is False
    assert procs.end_left({"pid": p.pid, "pid_start": ""}, 1) is False
    assert procs.end_left({}, 1) is False
    assert procs.process_start(p.pid) and procs.process_start(child)
    assert procs.end_left({"pid": p.pid, "pid_start": procs.process_start(p.pid)}, 2) is True
    assert procs.process_start(p.pid) is None and procs.process_start(child) is None


@LINUX
def test_kill_group_ends_the_children_too(family):
    p, child = family
    assert procs.group_alive(p.pid)
    started = time.monotonic()
    procs.kill_group(p.pid, 3)
    assert not procs.group_alive(p.pid) and procs.process_start(child) is None
    assert time.monotonic() - started < 3               # it ended politely: nobody waited for the limit


def alive(pid: int) -> bool:
    if os.name != "nt":
        return procs.process_start(pid) is not None if procs.LINUX else procs.group_alive(pid)
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True, errors="replace").stdout
    return f'"{pid}"' in out


ORPHANS = """
    import subprocess, sys
    middle = "import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=subprocess.DEVNULL).pid, flush=True)"
    subprocess.run([sys.executable, "-c", middle])
"""


def test_what_an_ended_process_left_running_is_ended():
    p = procs.start_group([sys.executable, "-c", textwrap.dedent(ORPHANS)], stdout=subprocess.PIPE, text=True)
    left = int(p.stdout.readline())
    p.stdout.close()
    assert p.wait(20) == 0 and alive(left)                  # its parent and grandparent are gone: only the group still finds it
    procs.kill_group(p.pid, 3)
    assert not alive(left)
    procs.kill_group(p.pid, 3)                              # a second time does nothing


def test_a_group_that_is_still_working_is_ended_whole():
    p = procs.start_group([sys.executable, "-c", textwrap.dedent(PARENT)], stdout=subprocess.PIPE, text=True)
    child = int(p.stdout.readline())
    p.stdout.close()
    assert alive(child)
    procs.kill_group(p.pid, 3)
    p.wait(5)
    assert not alive(child) and not alive(p.pid)


def test_a_program_that_is_not_there_is_said():
    with pytest.raises(OSError):
        procs.start_group(["no-such-program-anywhere"])


@pytest.mark.skipif(os.name != "nt", reason="Windows job objects")
def test_a_group_that_windows_does_not_accept_still_runs_and_ends(monkeypatch):
    monkeypatch.setattr(procs.winjob, "create", lambda: None)
    p = procs.start_group([sys.executable, "-c", textwrap.dedent(PARENT)], stdout=subprocess.PIPE, text=True)
    child = int(p.stdout.readline())
    p.stdout.close()
    procs.kill_group(p.pid, 3)
    p.wait(5)
    assert not alive(child)


def test_nothing_else_defines_killpg():
    files = [ROOT / "app" / "server.py", *(ROOT / "scripts").glob("*.py")]
    using = {f.name for f in files if re.search(r"os\.killpg\(|\"taskkill\"", f.read_text(encoding="utf-8"))}
    assert using == {"procs.py"}
