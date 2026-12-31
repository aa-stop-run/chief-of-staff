"""The verification that follows an install (scripts/installverify.py): attempts with a gap, two successes in a row, a time limit.
The clock and the wait are fakes; only the test of the attempt that is cut runs real processes."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import installverify as iv


class Clock:
    """A clock that only moves when somebody waits or an attempt takes time."""

    def __init__(self):
        self.now, self.slept = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def attempts(clock, codes, took=0.0, then=1):
    """An attempt that answers `codes` in order, then `then` for ever; `limits` keeps the time each one was given."""
    left, limits = list(codes), []

    def one(argv, cwd, limit):
        limits.append(limit)
        rc = left.pop(0) if left else then
        cut = limit if took > limit else 0
        clock.now += min(took, limit)
        return {"rc": None if cut else rc, "output": f"attempt {len(limits)}: {rc}", "cut": cut, "error": ""}
    one.limits = limits
    return one


def go(codes, timeout=120, took=0.0, then=1):
    clock = Clock()
    one = attempts(clock, codes, took, then)
    return iv.run(["check"], ".", timeout, attempt=one, clock=clock, sleep=clock.sleep), one, clock


def test_a_slow_service_passes():
    res, one, clock = go([1, 1, 0, 0])
    assert res["ok"] and len(one.limits) == 4 and clock.slept == [iv.GAP_S] * 3


def test_one_success_is_not_enough():
    res, one, _ = go([0, 1, 0, 0])
    assert res["ok"] and len(one.limits) == 4
    res, _, _ = go([0, 1])
    assert not res["ok"] and not res["once"]


def test_it_gives_up_within_the_time_limit():
    res, one, clock = go([], timeout=30, took=2.0)
    assert not res["ok"] and clock.now <= 30 and res["cut"] == 0
    assert res["output"] == f"attempt {len(one.limits)}: 1"


def test_an_attempt_running_at_the_limit_only_gets_the_time_left():
    _, one, clock = go([], timeout=22, took=60)
    assert one.limits == [10, 9] and clock.now == 22                    # 10 + 3 + 9, and no wait that would pass the limit


def test_time_out_after_one_success_says_so():
    res, _, _ = go([1, 1, 1, 0], timeout=10)
    assert not res["ok"] and res["once"] and res["output"] == "attempt 3: 1"
    res, _, _ = go([0], timeout=2)
    assert not res["ok"] and res["once"] and res["output"] == "" and res["cut"] == 0


def test_a_missing_program_fails_at_once_and_says_why(tmp_path):
    clock = Clock()
    res = iv.run(["no-such-program-here", "-x"], tmp_path, 120, clock=clock, sleep=clock.sleep)
    assert not res["ok"] and res["output"].startswith("could not run no-such-program-here: ") and clock.slept == []


def test_the_output_is_short_and_redacted(tmp_path):
    code = "import sys; print('x' * 200000); print('password=hunter22'); sys.exit(3)"
    r = iv.attempt([sys.executable, "-c", code], tmp_path, 20)
    assert r["rc"] == 3 and r["cut"] == 0 and len(r["output"]) <= 64000
    clock = Clock()
    res = iv.run([sys.executable, "-c", code], tmp_path, 3, clock=clock, sleep=clock.sleep)
    assert "[secret]" in res["output"] and "hunter22" not in res["output"] and len(res["output"]) <= 1500


def _alive(pid):
    if sys.platform.startswith("linux"):
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    if os.name == "nt":
        return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_a_cut_attempt_kills_its_children(tmp_path):
    pidfile = tmp_path / "pid"
    child = "import time; time.sleep(60)"
    code = ("import pathlib,subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c',%r]); "
            "pathlib.Path(%r).write_text(str(p.pid)); print('waiting', flush=True); time.sleep(60)" % (child, str(pidfile)))
    before = time.monotonic()
    r = iv.attempt([sys.executable, "-c", code], tmp_path, 2)
    assert time.monotonic() - before < 15 and r["cut"] == 2 and r["rc"] is None and "waiting" in r["output"]
    pid, end = int(pidfile.read_text()), time.monotonic() + 5
    while _alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not _alive(pid)


@pytest.mark.parametrize("limit,cut", [(0.2, 1), (10, 10)])
def test_a_cut_is_told_in_whole_seconds(limit, cut):
    res, _, _ = go([], timeout=limit, took=60)
    assert res["cut"] == cut


def test_a_last_attempt_cut_short_keeps_the_explanation(tmp_path):
    moment = [0.0]
    results = [{"rc": 1, "output": "«web» 0/1 up; unhealthy", "cut": 0, "error": ""},
               {"rc": None, "output": "", "cut": 1, "error": ""}]

    def attempt(argv, cwd, limit):
        moment[0] += 6 if len(results) == 2 else 1
        return results.pop(0)
    res = iv.run(["x"], tmp_path, 10, attempt=attempt, clock=lambda: moment[0], sleep=lambda s: None)
    assert res == {"ok": False, "output": "«web» 0/1 up; unhealthy", "once": False, "cut": 0} and not results
