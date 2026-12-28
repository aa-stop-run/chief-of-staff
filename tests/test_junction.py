"""The junction test: the target and the request's branch merged in a throw-away worktree, and the project's suite run there.
Real git repositories, real processes and the real test slot; the commands are small Python programs, so they also run on Windows."""
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import combine  # noqa: E402
import junction  # noqa: E402
import procs  # noqa: E402
import testslot  # noqa: E402
from test_integrate import BRANCH, _commit, _g, repo  # noqa: E402,F401

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")


def py(code: str) -> list:
    return [sys.executable, "-c", textwrap.dedent(code)]


def alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True, errors="replace").stdout
        return f'"{pid}"' in out
    return procs.process_start(pid) is not None if sys.platform.startswith("linux") else False


def until(check, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


class Bench:
    """A home with one test slot, a project whose target moved on after the branch started, and the runs' records."""

    def __init__(self, root, home, **kw):
        self.root, self.home, self.recs, self.seen, self.live = root, home, {}, {}, True
        self.dir = home / "state" / "features"
        self.runner = junction.Junctions(home, self.update, **{"poll_s": 0.1, "slot_poll_s": 0.1, "kill_after_s": 2.0, **kw})

    def update(self, fid, run, patch):
        rec = self.recs.get(fid, {})
        rec.update(patch)
        self.seen.setdefault(fid, []).append(rec.get("state"))
        return self.live

    def start(self, command, fid="login-1", timeout=60, title="Login"):
        job = {"fid": fid, "title": title, "path": str(self.root), "branch": BRANCH, "command": command, "timeout": timeout,
               "dir": str(self.dir / fid), **junction.heads(self.root, BRANCH)}
        self.recs[fid] = {}
        rec = self.runner.start(job)
        self.recs[fid] = {**rec, **self.recs[fid]}
        return self.recs[fid]

    def run(self, command, **kw):
        fid = kw.get("fid", "login-1")
        self.start(command, **kw)
        self.runner.wait(fid, 40)
        return self.recs[fid]

    def folders(self, fid="login-1"):
        return [p.name for p in (self.dir / fid).glob("junction*") if p.is_dir()]

    def clean(self, fid="login-1"):
        """Nothing is left: the project is free and git knows no worktree of the junction."""
        return self.runner.busy(self.root) is None and "junction" not in _g(self.root, "worktree", "list").replace(str(self.home), "") \
            and not self.folders(fid)


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "chief"
    (h / "state").mkdir(parents=True)
    (h / "projects.json").write_text(json.dumps({"test_slots": {"slots": 1, "min_free_mb": 0}}), encoding="utf-8")
    return h


@pytest.fixture
def bench(repo, home):  # noqa: F811
    root, _ = repo
    _commit(root, "other.py", "y = 1\n", "main moved on")
    b = Bench(root, home)
    yield b
    for fid in list(b.recs):
        b.runner.cancel(fid)
        b.runner.wait(fid, 20)


# ---------------------------------------------------------------- configuration
@pytest.mark.parametrize("text", ["{", "[]", '{"tests": []}', '{"tests": null}', '{"tests": {"P": null}}', '{"tests": {"P": {}}}', '{"tests": {"P": {"command": ""}}}',
                                  '{"tests": {"P": {"command": "x", "timeout": 7201}}}'])
def test_a_broken_config_blocks(home, text):
    (home / "projects.json").write_text(text, encoding="utf-8")
    entry, why = junction.read_entry(home, "P")
    assert entry == {} and why


def test_no_test_command_is_not_an_error(home):
    assert junction.read_entry(home, "P") == ({}, "")
    (home / "projects.json").write_text('{"tests": {"Other": {"command": "x"}}}', encoding="utf-8")
    assert junction.read_entry(home, "P") == ({}, "")
    (home / "projects.json").unlink()
    assert junction.read_entry(home, "P") == ({}, "")


def test_the_command_is_read_on_every_use(home):
    (home / "projects.json").write_text('{"tests": {"P": {"command": "run suite", "timeout": 7200}}}', encoding="utf-8")
    assert junction.read_entry(home, "P") == ({"command": ["run", "suite"], "timeout": 7200}, "")


# ---------------------------------------------------------------- decision
HEADS = {"into": "main", "into_head": "a1", "branch_head": "b2"}
ENTRY = {"command": ["run", "suite"], "timeout": 60}
OK, PUSH, BAD = {"ok": True, "mode": "merge"}, {"ok": True, "mode": "push"}, {"ok": False, "mode": "merge"}


def rec(state, **kw):
    return {"run": "r1", "state": state, **HEADS, "command_id": junction.command_id(ENTRY["command"]), **kw}


@pytest.mark.parametrize("plan,entry,error,behind,record,want", [
    (OK, ENTRY, "", 1, rec("running"), "testing"),
    (BAD, ENTRY, "", 1, rec("waiting"), "testing"),                    # a running test comes before the plan's problems
    (BAD, ENTRY, "", 1, None, "problems"),
    (PUSH, ENTRY, "", 1, {"merged_head": "x"}, "push"),
    (OK, ENTRY, "", 0, None, "not-needed"),
    (OK, {}, "broken", 0, None, "not-needed"),                         # a broken entry only matters when a test is needed
    (OK, ENTRY, "", None, None, "unknown"),
    (OK, {}, "broken", 1, rec("failed"), "invalid"),
    (OK, {}, "", 1, rec("passed"), "no-command"),
    (OK, ENTRY, "", 1, rec("passed"), "passed"),
    (OK, ENTRY, "", 1, rec("failed"), "failed"),
    (OK, ENTRY, "", 1, rec("not-run"), "not-run"),
    (OK, ENTRY, "", 1, rec("cancelled"), "cancelled"),
    (OK, ENTRY, "", 1, rec("conflict"), "conflict"),
    (OK, ENTRY, "", 1, rec("stale"), "start"),
    (OK, ENTRY, "", 1, rec("passed", into_head="old"), "start"),
    (OK, ENTRY, "", 1, rec("passed", branch_head="old"), "start"),
    (OK, ENTRY, "", 1, rec("passed", into="other"), "start"),
    (OK, ENTRY, "", 1, None, "start"),
])
def test_decide(plan, entry, error, behind, record, want):
    assert junction.decide(plan, entry, error, behind, record, HEADS) == want


def test_a_changed_command_makes_it_stale():
    other = {"command": ["run", "less"], "timeout": 60}
    assert junction.decide(OK, other, "", 1, rec("passed"), HEADS) == "start"
    assert junction.decide(OK, {**ENTRY, "timeout": 99}, "", 1, rec("passed"), HEADS) == "passed"       # only how long it may take
    assert junction.view(rec("passed"), HEADS, other, "")["stale"] is True
    assert junction.view(rec("passed"), HEADS, ENTRY, "")["stale"] is False


def test_the_view_has_no_process_data():
    full = rec("running", pid=1, pid_start="2", worktree="/w", owner=3, owner_start="4")
    v = junction.view(full, HEADS, ENTRY, "")
    assert not {"pid", "pid_start", "worktree", "owner", "owner_start", "command_id"} & set(v)
    assert v["stale"] is False and v["config_error"] == ""
    assert junction.view(rec("failed"), HEADS, {}, "broken") == {**{k: rec("failed")[k] for k in ("run", "state", *HEADS)},
                                                                "stale": False, "config_error": "broken"}
    assert junction.view({"merged_head": "x"}, HEADS, ENTRY, "") is None and junction.view(None, HEADS, ENTRY, "") is None


def test_behind_counts_what_the_branch_lacks(repo):  # noqa: F811
    root, _ = repo
    now = junction.heads(root, BRANCH)
    assert now["into"] == "main" and junction.behind(root, now["branch_head"], now["into_head"]) == 0
    _commit(root, "o.py", "1\n", "moved")
    now = junction.heads(root, BRANCH)
    assert junction.behind(root, now["branch_head"], now["into_head"]) == 1
    assert junction.behind(root, "nope", now["into_head"]) is None


# ---------------------------------------------------------------- running
def test_a_green_run(bench):
    head = _g(bench.root, "rev-parse", "HEAD")
    r = bench.run(py("""
        import pathlib
        assert pathlib.Path("new.py").exists() and pathlib.Path("other.py").exists()     # both sides are there
        print("7 passed, 1 skipped in 0.10s")
    """))
    assert r["state"] == "passed" and r["code"] == 0 and r["numbers"]["passed"] == 7 and r["ended"] >= r["started"]
    assert r["into_head"] == head and r["branch_head"] == _g(bench.root, "rev-parse", BRANCH)
    assert bench.clean() and _g(bench.root, "rev-parse", "HEAD") == head
    assert "pid" not in r or r["pid"] is None


def test_a_red_run_keeps_code_numbers_and_log(bench):
    r = bench.run(py("""
        import sys
        print("FAILED a.py::test_x - assert 0"); print("1 failed, 2 passed in 0.10s"); sys.exit(3)
    """))
    assert (r["state"], r["code"], r.get("reason", "")) == ("failed", 3, "")
    assert r["numbers"]["failed"] == 1 and r["failures"] == ["a.py::test_x"] and r["more"] == 0
    assert "1 failed" in Path(r["log"]).read_text(encoding="utf-8") and bench.clean()


def test_a_code_above_128_hints_at_a_signal(bench):
    r = bench.run(py("import sys; sys.exit(137)"))
    reason = None if os.name == "nt" else "signal"                  # Windows has no signals: there it is a code like any other
    assert (r["state"], r["code"], r.get("reason")) == ("failed", 137, reason) and r["numbers"] is None and bench.clean()


def test_a_conflict_never_runs_the_suite(bench, tmp_path):
    _commit(bench.root, "new.py", "x = 2\n", "main wrote the same file")
    mark = tmp_path / "ran"
    r = bench.run(py(f"open({str(mark)!r}, 'w').close()"))
    assert r["state"] == "conflict" and r["files"] == ["new.py"] and not mark.exists() and bench.clean()


def test_swapped_parents_are_not_a_result(repo, home):  # noqa: F811
    root, _ = repo
    _commit(root, "other.py", "y = 1\n", "main moved on")

    def moves_first(path, branches, dest):
        _commit(root, "late.py", "z\n", "moved just before the merge")
        return combine.run(path, branches, dest)
    b = Bench(root, home, combine_run=moves_first)
    r = b.run(py("pass"))
    assert (r["state"], r["reason"]) == ("not-run", "parents") and b.clean()


def test_a_worktree_that_cannot_be_made(repo, home):  # noqa: F811
    root, _ = repo

    def broken(*_a):
        raise combine.CombineError("disk full")
    b = Bench(root, home, combine_run=broken)
    r = b.run(py("pass"))
    assert (r["state"], r["reason"]) == ("not-run", "worktree") and "disk full" in r["detail"] and b.clean()


def test_a_command_that_cannot_start(bench):
    r = bench.run(["no-such-program-here"])
    assert (r["state"], r["reason"]) == ("not-run", "start") and "no-such-program-here" in r["detail"] and bench.clean()


def test_an_unexpected_error_frees_the_project(repo, home, capsys):  # noqa: F811
    root, _ = repo

    def bug(*_a):
        raise KeyError("bug")
    b = Bench(root, home, combine_run=bug)
    r = b.run(py("pass"))
    assert (r["state"], r["reason"]) == ("not-run", "internal") and b.clean()
    assert "KeyError" in capsys.readouterr().err


def test_the_command_gets_a_clean_environment(bench, monkeypatch, tmp_path):
    out = tmp_path / "env.json"
    for k in ("INVOCATION_ID", "JOURNAL_STREAM", "NOTIFY_SOCKET", "CHIEF_HOME", "CHIEF_WAIT_PID"):
        monkeypatch.setenv(k, "x")
    r = bench.run(py(f"import json, os; json.dump(sorted(os.environ), open({str(out)!r}, 'w'))"))
    names = {n.upper() for n in json.loads(out.read_text(encoding="utf-8"))}
    assert r["state"] == "passed" and "PATH" in names and ("HOME" in names or os.name == "nt")
    assert not {n for n in names if n.startswith("CHIEF_")} and not names & set(procs.SERVICE_VARS)


def test_the_thread_never_keeps_the_server_alive(repo, home):  # noqa: F811
    import threading
    made = []

    def spawn(**kw):
        made.append(threading.Thread(**kw))
        return made[-1]
    b = Bench(repo[0], home, spawn=spawn)
    b.run(py("pass"))
    assert len(made) == 1 and made[0].daemon is True


def test_a_thread_that_does_not_start_frees_the_project(repo, home):  # noqa: F811
    def spawn(**kw):
        raise RuntimeError("no threads left")
    b = Bench(repo[0], home, spawn=spawn)
    r = b.start(py("pass"))
    assert (r["state"], r["reason"]) == ("not-run", "internal") and b.runner.busy(b.root) is None


# ---------------------------------------------------------------- stopping
SLEEPER = "import time; time.sleep(60)"


def running(bench, fid="login-1"):
    return until(lambda: bench.recs[fid].get("state") == "running" and bench.recs[fid])


def test_one_per_project(bench):
    bench.start(py(SLEEPER))
    with pytest.raises(junction.Busy) as e:
        bench.start(py("pass"), fid="other-1", title="Other")
    assert e.value.title == "Login" and e.value.fid == "login-1"
    assert bench.runner.busy(bench.root)["fid"] == "login-1"


def test_cancel_kills_the_group_and_removes_the_worktree(bench):
    bench.start(py(SLEEPER))
    pid = running(bench)["pid"]
    assert Path(bench.recs["login-1"]["worktree"]).is_dir()
    start = time.time()
    bench.runner.cancel("login-1")
    assert time.time() - start < 0.5                                   # it only says so: the thread does the work
    bench.runner.wait("login-1", 20)
    assert not alive(pid) and bench.clean()


def child_command(pidfile, code=SLEEPER):
    """A suite that starts a process of its own, writes that process's pid and waits."""
    return py(f"""
        import subprocess, sys, time
        p = subprocess.Popen([sys.executable, "-c", {code!r}])
        open({str(pidfile)!r}, "w").write(str(p.pid))
        time.sleep(60)
    """)


def test_a_timeout_kills_the_whole_group(bench, tmp_path):
    pidfile = tmp_path / "child.pid"
    r = bench.run(child_command(pidfile), timeout=2)
    assert (r["state"], r["reason"]) == ("not-run", "timeout") and bench.clean()
    assert not alive(int(pidfile.read_text()))


def test_a_suite_that_ignores_the_polite_signal_is_killed(bench, tmp_path):
    pidfile = tmp_path / "child.pid"
    stubborn = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    bench.start(child_command(pidfile, stubborn))
    pid = int(until(lambda: pidfile.exists() and pidfile.read_text()))
    time.sleep(0.5)
    bench.runner.cancel("login-1")
    bench.runner.wait("login-1", 20)
    assert not alive(pid) and bench.clean()


def test_what_a_finished_suite_leaves_running_is_ended(bench, tmp_path):
    pidfile = tmp_path / "child.pid"
    r = bench.run(py(f"""
        import subprocess, sys
        p = subprocess.Popen([sys.executable, "-c", {SLEEPER!r}])
        open({str(pidfile)!r}, "w").write(str(p.pid))
    """))
    assert r["state"] == "passed" and not alive(int(pidfile.read_text())) and bench.clean()


def test_waiting_does_not_use_the_timeout(bench):
    slot = testslot.take_any(testslot.slot_dir(bench.home), 1)
    try:
        bench.start(py("print('1 passed in 0.01s')"), timeout=1)
        until(lambda: bench.recs["login-1"].get("state") == "waiting")
        time.sleep(2)
        assert bench.recs["login-1"]["state"] == "waiting" and "since" not in bench.recs["login-1"]
    finally:
        slot.release()
    bench.runner.wait("login-1", 30)
    assert bench.recs["login-1"]["state"] == "passed"


@pytest.mark.parametrize("side", ["target", "branch"])
def test_a_move_during_the_test_stops_it(bench, repo, side):  # noqa: F811
    root, work = repo
    bench.start(py(SLEEPER))
    pid = running(bench)["pid"]
    _commit(root if side == "target" else work, "late.py", "z\n", "moved")
    bench.runner.wait("login-1", 20)
    r = bench.recs["login-1"]
    assert (r["state"], r["reason"]) == ("stale", "moved") and not alive(pid) and bench.clean()


@pytest.mark.parametrize("field", ["into", "branch_head"])
def test_one_failed_reading_does_not_throw_the_test_away(bench, monkeypatch, field):
    real, asked = junction.heads, []

    def flaky(*a):
        asked.append(1)
        return {**real(*a), **({field: ""} if len(asked) == 3 else {})}      # the first is the start's, git fails once in the middle
    monkeypatch.setattr(junction, "heads", flaky)
    bench.start(py("import time; time.sleep(1.5)"))
    bench.runner.wait("login-1", 30)
    assert bench.recs["login-1"]["state"] == "passed" and len(asked) > 4


@pytest.mark.parametrize("field", ["into", "branch_head"])
def test_a_field_that_stays_empty_stops_the_test(bench, monkeypatch, field):
    bench.start(py(SLEEPER))
    pid = running(bench)["pid"]
    real = junction.heads
    monkeypatch.setattr(junction, "heads", lambda *a: {**real(*a), field: ""})      # a detached HEAD, a deleted branch
    bench.runner.wait("login-1", 20)
    r = bench.recs["login-1"]
    assert (r["state"], r["reason"]) == ("stale", "moved") and not alive(pid) and bench.clean()


def test_a_run_nobody_wants_any_more_stops(bench):
    bench.live = False                                                 # the request says this run is not its run
    bench.start(py(SLEEPER))
    bench.runner.wait("login-1", 20)
    assert bench.clean()


# ---------------------------------------------------------------- restart
def suite_process(tmp_path):
    return subprocess.Popen(py(SLEEPER), start_new_session=True, stdin=subprocess.DEVNULL)


def left(bench, proc, **kw):
    """The record a server that died in the middle of a test leaves, with its worktree."""
    dest = bench.dir / "login-1" / "junction"
    combine.run(str(bench.root), [BRANCH], str(dest))
    return {"run": "r1", "state": "running", "pid": proc.pid, "pid_start": procs.process_start(proc.pid), "worktree": str(dest),
            "owner": 2 ** 22 + 1, "owner_start": "1", **kw}


@LINUX
def test_recovery_kills_only_a_confirmed_process(bench, tmp_path):
    p = suite_process(tmp_path)
    try:
        r = left(bench, p, pid_start="1")                              # the pid now belongs to somebody else
        patch = junction.recover(r, str(bench.root))
        assert (patch["state"], patch["reason"]) == ("not-run", "restart") and p.poll() is None and bench.clean()
        r = left(bench, p)
        assert junction.recover(r, str(bench.root))["state"] == "not-run"
        assert p.wait(5) != 0 and bench.clean()
    finally:
        p.kill()


@LINUX
def test_recovery_leaves_a_live_server_its_test(bench, tmp_path):
    p = suite_process(tmp_path)
    try:
        r = left(bench, p, owner=os.getpid(), owner_start=procs.process_start(os.getpid()))
        assert junction.recover(r, str(bench.root)) is None
        assert p.poll() is None and Path(r["worktree"]).is_dir()
    finally:
        p.kill()
        combine.remove(str(bench.root), r["worktree"])


def test_recovery_never_removes_a_folder_that_is_not_a_junction(bench, tmp_path):
    keep = tmp_path / "precious"
    keep.mkdir()
    r = {"run": "r1", "state": "preparing", "worktree": str(keep), "owner": 0, "owner_start": ""}
    assert junction.recover(r, str(bench.root))["reason"] == "restart" and keep.is_dir()


def test_without_proc_nothing_is_killed_or_removed(bench, monkeypatch):
    monkeypatch.setattr(junction, "LINUX", False)
    dest = bench.dir / "login-1" / "junction"
    dest.mkdir(parents=True)
    r = {"run": "r1", "state": "running", "pid": os.getpid(), "pid_start": "", "worktree": str(dest), "owner": 1, "owner_start": ""}
    assert junction.recover(r, str(bench.root))["detail"] == "orphan" and dest.is_dir()


def test_a_folder_that_cannot_be_removed_is_left_for_the_next_run(bench, monkeypatch):
    stuck = bench.dir / "login-1" / "junction"
    stuck.mkdir(parents=True)
    real = combine.remove
    monkeypatch.setattr(combine, "remove", lambda repo, dest: None if Path(dest) == stuck else real(repo, dest))
    r = bench.run(py("pass"))
    assert r["state"] == "passed" and Path(r["log"]).name == "junction.log"
    assert bench.folders() == ["junction"]
    monkeypatch.setattr(combine, "remove", real)
    bench.run(py("pass"))
    assert bench.clean()


@LINUX
def test_the_start_of_a_process_identifies_it():
    assert procs.process_start(os.getpid()) and procs.process_start(2 ** 22 + 1) is None
    p = subprocess.Popen(py("pass"))
    until(lambda: procs.process_start(p.pid) is None)               # a zombie counts as gone
    p.wait()
