"""«Integrate» with the junction test: what the user is shown, what the server accepts and what it refuses.
Real git repositories with a bare remote, the real integrator, the real test slot."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
import junction  # noqa: E402
from features import DONE, FeatureError, Features  # noqa: E402
from test_auto_review import Fake  # noqa: E402
from test_chief_actions import _repo  # noqa: E402
from test_integrate import _commit, _g  # noqa: E402
from test_junction import alive, py, until  # noqa: E402

SLEEPER = "import time; time.sleep(60)"
# the whole suite of the little project: every t_*.py runs; the last line is what a suite would print
SUITE = py("""
    import glob, runpy, sys
    sys.path.insert(0, ".")
    ok, bad = 0, []
    for p in sorted(glob.glob("t_*.py")):
        try:
            runpy.run_path(p); ok += 1
        except Exception as e:
            bad.append(p); print(f"FAILED {p}::test - {e!r}")
    print(f"{len(bad)} failed, {ok} passed in 0.01s" if bad else f"{ok} passed in 0.01s")
    sys.exit(1 if bad else 0)
""")


class World:
    def __init__(self, tmp):
        self.tmp, self.home, self.root, self.bare = tmp, tmp / "chief", tmp / "proj", tmp / "remote.git"
        (self.home / "state").mkdir(parents=True)
        self.root.mkdir()
        _repo(self.root)
        _g(self.root, "branch", "-M", "main")
        _commit(self.root, "a.py", "def f():\n    return 1\n", "a")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        _g(self.root, "remote", "add", "origin", str(self.bare))
        _g(self.root, "push", "-q", "-u", "origin", "main")
        self.fake = Fake()
        self.runner = junction.Junctions(self.home, lambda *a: self.fs.junction_update(*a), poll_s=0.1, slot_poll_s=0.1, kill_after_s=2.0)
        self.fs = self.features()
        self.command(SUITE)

    def features(self, **kw):
        return Features(self.home / "state", self.fake.launch, self.fake.is_active, integrator=chief.integrate_request, cleaner=chief.cleanup_request,
                        **{"junctions": self.runner, "tests_entry": lambda name: junction.read_entry(self.home, name), **kw})

    def config(self, tests):
        cfg = {"test_slots": {"slots": 1, "min_free_mb": 0}, **({} if tests is None else {"tests": tests})}
        (self.home / "projects.json").write_text(json.dumps(cfg), encoding="utf-8")

    def command(self, argv, timeout=60):
        self.config({"Alfa": {"command": argv, "timeout": timeout}})

    def request(self, title, files):
        """A finished request the pipeline committed: its branch holds `files` on top of the present main."""
        f = self.fs.create("Alfa", title, "desc", None, path=str(self.root))
        work = self.fs._dir(f["id"]) / "work"
        _g(self.root, "worktree", "add", "-q", "-b", f"feat/{f['id']}", str(work))
        for name, text in files.items():
            _commit(work, name, text, f"{title}: {name}")
        fs = self.fs._load()
        row = self.fs._get(fs, f["id"])
        row["status"] = DONE
        row["history"].append({"at": "2026-01-01T00:00:00", "stage": "review", "event": "committed", "note": ""})
        self.fs._save(fs)
        return f["id"]

    def row(self, fid):
        return self.fs._get(self.fs._load(), fid)

    def rec(self, fid):
        return self.row(fid).get("junction") or {}

    def test_it(self, fid, **kw):
        """Click «Integrate…» and wait for the result."""
        assert self.fs.integrate_plan(fid, **kw) == {"testing": True}
        assert self.runner.wait(fid, 40)
        return self.rec(fid)

    def running(self, fid):
        return until(lambda: self.rec(fid).get("state") == "running" and self.rec(fid))

    def heads(self):
        return _g(self.root, "rev-parse", "HEAD"), _g(self.bare, "rev-parse", "main")

    def events(self, fid):
        return [h["event"] for h in self.row(fid)["history"]]


@pytest.fixture
def w(tmp_path):
    world = World(tmp_path)
    yield world
    for f in world.fs._load():
        world.runner.cancel(f["id"])
        world.runner.wait(f["id"], 20)


def two(w):
    """Two requests from the same main, each green alone: one renames `f`, the other adds a test that uses it."""
    a = w.request("Rename", {"a.py": "def g():\n    return 1\n"})
    b = w.request("Use it", {"t_f.py": "from a import f\nassert f() == 1\n"})
    w.fs.integrate(a, w.fs.integrate_plan(a)["expect"])
    return a, b


def moved(w, files=None, **kw):
    """A request whose target has moved on since."""
    fid = w.request(kw.get("title", "Late"), files or {"t_ok.py": "assert True\n"})
    _commit(w.root, "other.py", "y = 1\n", "main moved on")
    return fid


def red(w):
    fid = moved(w)
    w.command(py("import sys; print('1 failed, 4 passed in 0.01s'); sys.exit(1)"))
    assert w.test_it(fid)["state"] == "failed"
    return fid


# ---------------------------------------------------------------- the barrier
def test_two_green_branches_that_fail_together_do_not_integrate(w):
    _, b = two(w)
    before = w.heads()
    r = w.test_it(b)
    assert r["state"] == "failed" and r["numbers"]["failed"] == 1 and r["failures"] == ["t_f.py::test"]
    plan = w.fs.integrate_plan(b)
    assert not plan["ok"] and plan["problems"] == [junction.WHY["failed"]]
    with pytest.raises(FeatureError, match="failed"):
        w.fs.integrate(b, plan["expect"])
    assert w.heads() == before and "junction test failed" in w.events(b)


def test_a_green_junction_integrates_exactly_what_was_tested(w):
    fid = moved(w)
    r = w.test_it(fid)
    assert r["state"] == "passed"
    plan = w.fs.integrate_plan(fid)
    assert plan["ok"] and plan["expect"]["junction"] == {"state": "passed", "run": r["run"], "anyway": False}
    w.fs.integrate(fid, plan["expect"])
    assert _g(w.root, "rev-parse", "HEAD^1", "HEAD^2").split() == [r["into_head"], r["branch_head"]]
    assert w.heads()[0] == w.heads()[1] and w.rec(fid) == {}
    assert [e for e in w.events(fid) if "junction" in e or e == "integrated"] == ["junction test started", "junction test passed", "integrated"]


def test_no_process_when_not_needed_or_not_configured(w, monkeypatch):
    monkeypatch.setattr(w.runner, "start", lambda job: pytest.fail("nothing should run"))
    still = w.request("Still", {"n.py": "1\n"})
    plan = w.fs.integrate_plan(still)
    assert plan["ok"] and plan["notes"] == [junction.NOTE_NOT_NEEDED]
    _commit(w.root, "other.py", "y = 1\n", "main moved on")
    w.config(None)
    plan = w.fs.integrate_plan(still)
    assert plan["ok"] and plan["notes"] == [junction.NOTE_NO_COMMAND]
    w.fs.integrate(still, plan["expect"])
    assert w.events(still)[-1] == "integrated"


def test_a_direct_confirmation_is_refused(w):
    fid = moved(w)
    before = w.heads()
    base = {k: v for k, v in chief.integrate_request(str(w.root), w.fs._dir(fid) / "work", f"feat/{fid}")["expect"].items()}

    def refused(expect, **kw):
        with pytest.raises(FeatureError):
            w.fs.integrate(fid, expect, **kw)
        assert w.heads() == before
    refused(base)                                                                          # no result at all
    refused({**base, "junction": {"state": "passed", "run": "", "anyway": False}})         # invented
    refused({**base, "junction": {"state": "start", "run": "", "anyway": False}})          # the truth, which is «not tested»
    refused({**base, "junction": {"state": "start", "run": "", "anyway": True}}, anyway=True)
    w.command(py(SLEEPER))
    assert w.fs.integrate_plan(fid) == {"testing": True}
    w.running(fid)
    refused({**base, "junction": {"state": "testing", "run": w.rec(fid)["run"], "anyway": False}})       # during the test
    w.fs.cancel_junction(fid)
    w.runner.wait(fid, 20)
    w.command(SUITE)
    assert w.test_it(fid)["state"] == "passed"
    good = w.fs.integrate_plan(fid)["expect"]
    w.command([*SUITE, "less"])                                                            # another command: out of date
    refused(good)


def test_a_moved_target_is_tested_again(w):
    fid = moved(w)
    first = w.test_it(fid)
    _commit(w.root, "third.py", "z\n", "moved again")
    assert w.test_it(fid)["run"] != first["run"]


def test_the_plans_own_problems_come_first(w, monkeypatch):
    fid = moved(w)
    (w.root / "a.py").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(w.runner, "start", lambda job: pytest.fail("nothing should run"))
    plan = w.fs.integrate_plan(fid)
    assert not plan["ok"] and "uncommitted" in plan["problems"][0]


def test_a_problem_that_clears_up_during_the_confirmation_does_not_open_the_barrier(w, monkeypatch):
    fid = moved(w)
    before, expect = w.heads(), w.fs._plan_of(w.row(fid))["expect"]
    (w.root / "a.py").write_text("mine", encoding="utf-8")
    plan_of = w.fs._plan_of

    def cleared_right_after(f):
        plan = plan_of(f)
        _g(w.root, "checkout", "--", "a.py")
        return plan
    monkeypatch.setattr(w.fs, "_plan_of", cleared_right_after)
    with pytest.raises(FeatureError, match="uncommitted"):
        w.fs.integrate(fid, expect)
    assert w.heads() == before


def test_a_conflict_of_the_merge_itself_names_the_real_files(w):
    fid = moved(w, {"ação nova.py": "y = 2\n"})
    _commit(w.root, "ação nova.py", "y = 1\n", "the same file")
    w.config(None)                                                  # nothing tested before: the merge finds the conflict
    with pytest.raises(FeatureError, match="ação nova.py"):
        w.fs.integrate(fid, w.fs.integrate_plan(fid)["expect"])


@pytest.mark.parametrize("tests", [[], {"Alfa": None}, {"Alfa": {"command": ""}}])
def test_a_broken_entry_blocks_and_says_why(w, tests):
    fid = moved(w)
    w.config(tests)
    plan = w.fs.integrate_plan(fid)
    assert not plan["ok"] and "tests entry" in plan["problems"][0]
    with pytest.raises(FeatureError, match="tests entry"):
        w.fs.integrate(fid, plan["expect"])


def test_a_conflict_cannot_be_ignored(w):
    fid = moved(w, {"other.py": "y = 2\n"})
    r = w.test_it(fid)
    assert r["state"] == "conflict" and r["files"] == ["other.py"]
    plan = w.fs.integrate_plan(fid)
    assert not plan["ok"] and "other.py" in plan["problems"][0]
    for call in (lambda: w.fs.integrate_plan(fid, anyway=True),
                 lambda: w.fs.integrate(fid, {**plan["expect"], "junction": {**plan["expect"]["junction"], "anyway": True}}, anyway=True)):
        with pytest.raises(FeatureError):
            call()
    assert w.fs.integrate_plan(fid, again=True)["ok"] is False                # nor tested again: it would conflict again


# ---------------------------------------------------------------- the user's decisions
@pytest.mark.parametrize("how", ["failed", "not-run", "cancelled"])
def test_integrate_anyway(w, how):
    if how == "failed":
        fid = red(w)
    elif how == "not-run":
        fid = moved(w)
        w.command(["no-such-program-here"])
        assert w.test_it(fid)["reason"] == "start"
    else:
        fid = moved(w)
        w.command(py(SLEEPER))
        w.fs.integrate_plan(fid)
        w.running(fid)
        w.fs.cancel_junction(fid)
        w.runner.wait(fid, 20)
    before, r = w.heads(), w.rec(fid)
    assert r["state"] == how
    assert not w.fs.integrate_plan(fid)["ok"]
    plan = w.fs.integrate_plan(fid, anyway=True)
    assert plan["ok"] and plan["commands"] and plan["notes"] == [junction.NOTE_ANYWAY] and w.heads() == before
    w.fs.integrate(fid, plan["expect"], anyway=True)
    assert w.heads()[0] != before[0] and w.heads()[0] == w.heads()[1]
    note = next(h["note"] for h in w.row(fid)["history"] if h["event"] == "integrated despite the junction test")
    assert how in note and r["into_head"][:10] in note and r["branch_head"][:10] in note
    assert {"failed": "1 failed", "not-run": "start", "cancelled": "cancelled"}[how] in note


def test_anyway_is_refused(w):
    fid = red(w)
    before = w.heads()
    normal, ignoring = w.fs.integrate_plan(fid)["expect"], w.fs.integrate_plan(fid, anyway=True)["expect"]
    for expect, anyway in ((ignoring, False), (normal, True), (normal, False)):         # only in the request, or only in the plan
        with pytest.raises(FeatureError):
            w.fs.integrate(fid, expect, anyway=anyway)
    w.config([])                                                                         # invalid configuration
    for call in (lambda: w.fs.integrate_plan(fid, anyway=True), lambda: w.fs.integrate(fid, ignoring, anyway=True)):
        with pytest.raises(FeatureError):
            call()
    w.command(py(SLEEPER))                                                               # another command: the result is out of date
    with pytest.raises(FeatureError):
        w.fs.integrate(fid, ignoring, anyway=True)
    with pytest.raises(FeatureError):
        w.fs.integrate_plan(fid, anyway=True)
    w.fs.integrate_plan(fid)
    w.running(fid)
    for call in (lambda: w.fs.integrate_plan(fid, anyway=True), lambda: w.fs.integrate(fid, ignoring, anyway=True)):
        with pytest.raises(FeatureError):
            call()
    assert w.heads() == before


def test_testing_again_replaces_the_result(w):
    fid = red(w)
    first = w.rec(fid)["run"]
    w.command(py("import sys; print('1 failed, 4 passed in 0.01s'); sys.exit(1)"))       # the same command: still the same result
    assert not w.fs.integrate_plan(fid)["ok"] and w.rec(fid)["run"] == first
    assert w.test_it(fid, again=True)["run"] != first


def test_testing_right_after_cancelling_says_so(w):
    fid = moved(w)
    w.command(py(SLEEPER))
    w.fs.integrate_plan(fid)
    w.running(fid)
    w.fs.cancel_junction(fid)
    assert w.rec(fid)["state"] == "cancelled" and w.events(fid)[-1] == "junction test cancelled"
    if os.name != "nt":                      # Windows ends it at once: there may be nothing «still ending»
        with pytest.raises(FeatureError, match="still ending"):
            w.fs.integrate_plan(fid, again=True)
        assert w.rec(fid)["state"] == "cancelled"
    w.runner.wait(fid, 20)
    with pytest.raises(FeatureError, match="no junction test is running"):
        w.fs.cancel_junction(fid)


def test_a_second_card_is_refused_with_the_name_of_the_first(w):
    a, b = w.request("First", {"n.py": "1\n"}), w.request("Second", {"m.py": "1\n"})
    _commit(w.root, "other.py", "y = 1\n", "main moved on")
    w.command(py(SLEEPER))
    w.fs.integrate_plan(a)
    with pytest.raises(FeatureError, match="«First»"):
        w.fs.integrate_plan(b)
    assert w.rec(b) == {}


def test_other_requests_are_not_blocked(w):
    fid = moved(w)
    w.command(py(SLEEPER))
    w.fs.integrate_plan(fid)
    w.running(fid)
    other = w.fs.create("Alfa", "Another", "desc", None, path=str(w.root))["id"]
    w.fake.active = set()
    (w.fs._dir(other) / "spec.md").write_text("# Spec\n", encoding="utf-8")
    fs = w.fs._load()
    w.fs._get(fs, other)["status"] = "awaiting"
    w.fs._save(fs)
    start = time.time()
    w.fs.approve(other)
    assert time.time() - start < 2 and w.rec(fid)["state"] == "running"


# ---------------------------------------------------------------- push, finishing, clean-up, restart
def test_retrying_only_the_push_does_not_test(w, tmp_path):
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(w.bare), str(other)], check=True)
    _g(other, "config", "user.email", "o@example.com")
    _g(other, "config", "user.name", "o")
    _commit(other, "o.py", "1\n", "remote moved")
    _g(other, "push", "-q", "origin", "HEAD:main")
    fid = w.request("Pushed later", {"n.py": "1\n"})
    with pytest.raises(FeatureError, match="push"):
        w.fs.integrate(fid, w.fs.integrate_plan(fid)["expect"])
    made = _g(w.root, "rev-parse", "HEAD")
    assert w.rec(fid) == {"merged_head": made}
    plan = w.fs.integrate_plan(fid)
    assert plan["ok"] and plan["mode"] == "push" and plan["notes"] == []
    _g(w.root, "pull", "-q", "--no-rebase", "--no-edit", "origin", "main")
    _g(other, "commit", "-q", "--allow-empty", "-m", "again")
    _g(other, "push", "-q", "origin", "HEAD:main")
    plan = w.fs.integrate_plan(fid)
    assert plan["ok"] and plan["notes"] == [junction.NOTE_PUSH]
    with pytest.raises(FeatureError, match="push"):                      # refused again, with nothing merged this time
        w.fs.integrate(fid, plan["expect"])
    assert w.rec(fid) == {"merged_head": made} and w.fs.integrate_plan(fid)["notes"] == [junction.NOTE_PUSH]


@pytest.mark.parametrize("how", ["skip", "cleanup"])
def test_finishing_or_cleaning_up_stops_the_test(w, how):
    fid = moved(w)
    w.command(py(SLEEPER))
    w.fs.integrate_plan(fid)
    r = w.running(fid)
    if how == "skip":
        w.fs.skip_landing(fid, "integrate")
    else:
        w.fs.cleanup(fid, force=True)
    w.runner.wait(fid, 20)
    assert w.rec(fid) == {} and "junction" not in w.row(fid)
    assert not alive(r["pid"]) and not Path(r["worktree"]).exists() and w.runner.busy(w.root) is None


def test_an_update_of_another_run_is_ignored(w):
    fid = red(w)
    assert w.fs.junction_update(fid, w.rec(fid)["run"], {"state": "passed"}) is False       # it already ended
    assert w.fs.junction_update(fid, "zzz", {"state": "passed"}) is False and w.fs.junction_update("nope-1", "zzz", {}) is False
    assert w.rec(fid)["state"] == "failed"


def test_a_finished_record_keeps_no_process_data(w):
    assert not set(junction.PRIVATE) & set(w.rec(red(w)))


def test_a_restart_in_the_middle_is_said_on_the_card(w):
    fid = moved(w)
    fs = w.fs._load()
    w.fs._get(fs, fid)["junction"] = {"run": "r1", "state": "running", "owner": 2 ** 22 + 1, "owner_start": "1", "pid": None, "worktree": ""}
    w.fs._save(fs)
    w.features().recover_junctions()
    assert (w.rec(fid)["state"], w.rec(fid)["reason"]) == ("not-run", "restart") and w.events(fid)[-1] == "junction test did not run"


def test_without_a_runner_integrating_is_as_before(w):
    fid = moved(w)
    plain = w.features(junctions=None, tests_entry=None)
    plan = plain.integrate_plan(fid)
    assert plan["ok"] and "junction" not in plan["expect"] and "notes" not in plan
    plain.recover_junctions()
    plain.integrate(fid, plan["expect"])
    assert w.events(fid)[-1] == "integrated"
