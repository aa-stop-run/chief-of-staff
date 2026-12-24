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


def test_nothing_else_defines_killpg():
    files = [ROOT / "app" / "server.py", *(ROOT / "scripts").glob("*.py")]
    using = {f.name for f in files if re.search(r"os\.killpg\(|\"taskkill\"", f.read_text(encoding="utf-8"))}
    assert using == {"procs.py"}
