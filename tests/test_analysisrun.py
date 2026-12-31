"""The code analysis, run by the server on a throw-away copy of the last commit: one at a time, and whatever goes wrong the previous
document stays. Real git repositories and real processes; Archify is a small stand-in that lists and quotes what it was given."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import analysisrun  # noqa: E402
import archify  # noqa: E402
import chief  # noqa: E402
import documents  # noqa: E402
import procs  # noqa: E402
from test_archify import source  # noqa: E402
from test_documents import commit, head, make_repo  # noqa: E402
from test_integrate import _g  # noqa: E402

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
pytestmark = pytest.mark.skipif(archify.shutil.which("node") is None, reason="node is not installed")
FAKE = r"""
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join, relative } from "node:path";
import { spawn } from "node:child_process";
const [, , root, , out, , lang] = process.argv.slice(2), { FAKE_MODE: mode, FAKE_LOG: log, FAKE_GATE: gate } = process.env;
const say = (w) => log && appendFileSync(log, w + " " + root + "\n");
const files = [], walk = (d) => { for (const e of readdirSync(d, { withFileTypes: true })) {
  if (e.name === ".git") continue; const p = join(d, e.name);
  if (e.isDirectory()) walk(p); else files.push({ path: relative(root, p).split("\\").join("/"), sourceText: readFileSync(p, "utf8") }); } };
say("start");
if (mode === "fail") {
  console.log("noise");
  console.log(JSON.stringify({ status: "error", diagnostics: [{ message: "Cannot read " + root + " password=hunter2hunter2 " + "x".repeat(600) }] }));
  process.exit(2);
}
if (mode === "crash") { console.log("Error: out of memory"); process.exit(134); }
if (mode === "hang") {
  spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" });
  await new Promise(() => setInterval(() => {}, 1000));
}
while (gate && !existsSync(gate)) await new Promise((r) => setTimeout(r, 20));
walk(root);
mkdirSync(join(out, "analysis"), { recursive: true });
writeFileSync(join(out, "analysis", "raw-facts.json"), JSON.stringify({ files: mode === "empty" ? [] : files,
  ...(process.env.FAKE_IMPORTS ? { imports: JSON.parse(process.env.FAKE_IMPORTS) } : {}) }));
if (mode !== "nopage")
  writeFileSync(join(out, "analysis", "repo.analysis.html"), "<title>" + root.split(/[\\/]/).pop() + "</title>" + lang + JSON.stringify(files) + JSON.stringify(process.argv));
say("end");
"""


def until(check, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError("it did not happen in time")


class Bench:
    def __init__(self, tmp_path, monkeypatch):
        self.mp, self.log, self.gate = monkeypatch, tmp_path / "log.txt", tmp_path / "gate"
        self.home, self.temp = tmp_path / "home", Path(tempfile.mkdtemp(prefix="t-"))
        monkeypatch.setattr(tempfile, "tempdir", str(self.temp))
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        src = source(tmp_path / "audited", FAKE)
        monkeypatch.setattr(archify, "TREE_HASH", archify.tree_hash(src))
        archify.install(self.home, src)
        self.store = documents.Store(self.home / "state")
        self.runs = self.new()
        self.repo = make_repo(tmp_path / "one" / "repo", {"a.py": "print('one')", "app/b.py": "2", "app/ação.py": "3"})

    def new(self):
        return analysisrun.Runs(self.home, self.store, chief.secret_paths)

    def mode(self, m):
        self.mp.setenv("FAKE_MODE", m)

    def hold(self):
        self.mp.setenv("FAKE_GATE", str(self.gate))

    def release(self):
        self.gate.write_text("", encoding="utf-8")

    def go(self, repo=None, lang="py", folder="", wait=True):
        doc = self.runs.start(str(repo or self.repo), lang, folder)
        if wait:
            assert self.runs.wait(doc, 20)
        return doc

    def entry(self, doc, repo=None):
        return self.store.get(str(repo or self.repo), doc)

    def logged(self):
        return [ln.split(" ")[0] for ln in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def started(self, n):
        return until(lambda: self.logged().count("start") >= n)

    def text(self, doc, repo=None):
        return self.store.html(str(repo or self.repo), doc).read_text(encoding="utf-8")

    def clean(self, *repos):
        """Nothing is left: no temporary folder, no copy of the commit, no worktree registered."""
        assert list(self.temp.iterdir()) == [] and not list(self.store.root.glob("*/work/*"))
        for r in repos or (self.repo,):
            assert len(git(r, "worktree", "list").splitlines()) == 1


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8").stdout


@pytest.fixture
def b(tmp_path, monkeypatch):
    x = Bench(tmp_path, monkeypatch)
    yield x
    x.release()
    for doc in list(x.runs._jobs):
        x.runs.cancel(str(x.repo), doc)
        x.runs.wait(doc, 10)
    archify.shutil.rmtree(x.temp, ignore_errors=True)


def test_an_analysis_is_saved_with_commit_branch_files_and_no_cost(b):
    e = b.entry(b.go())
    assert (e["commit"], e["branch"], e["cost"], e["kind"], e["lang"], e["folder"]) == (head(b.repo), "main", 0, "analysis", "py", "")
    assert sorted(e["files"]) == ["a.py", "app/ação.py", "app/b.py"] and e["removed"] == [] and "run" not in e and time.time() - e["at"] < 60
    assert "<title>repo</title>py" in b.text(e["id"])          # the page is named after the project, not after the temporary copy
    b.clean()


def test_the_page_holds_no_folder_of_the_chief(b):
    text = b.text(b.go())
    assert '"--out","repo' in text                         # the stand-in writes its command line, as Archify does
    for at in (b.home, b.temp):
        assert str(at) not in text and json.dumps(str(at))[1:-1] not in text


def test_two_requests_run_one_after_the_other_and_the_checkout_is_untouched(b):
    (b.repo / "a.py").write_text("changed, not committed", encoding="utf-8")
    (b.repo / "untracked.py").write_text("x", encoding="utf-8")

    def state():
        return [git(b.repo, *a) for a in (["status", "--porcelain"], ["worktree", "list"], ["branch", "-a"])]
    before = state()
    b.hold()
    one, two = b.go(wait=False), b.go(folder="app", wait=False)
    b.started(1)
    time.sleep(0.3)
    assert b.logged() == ["start"]
    assert b.entry(one)["run"]["state"] == "running" and b.entry(two)["run"]["state"] == "waiting"
    b.release()
    assert b.runs.wait(one, 20) and b.runs.wait(two, 20)
    assert b.logged() == ["start", "end", "start", "end"]
    assert b.entry(one)["commit"] and b.entry(two)["commit"] and state() == before
    b.clean()


def test_uncommitted_changes_are_not_analysed(b):
    (b.repo / "a.py").write_text("SECRET_DRAFT", encoding="utf-8")
    (b.repo / ".env").write_text("TOKEN_VALUE", encoding="utf-8")
    text = b.text(b.go())
    assert "SECRET_DRAFT" not in text and "TOKEN_VALUE" not in text and "print('one')" in text


def test_a_tracked_credentials_file_is_left_out_and_listed(b):
    commit(b.repo, {"credentials.json": "MARKER_1", "conf/.env.py": "MARKER_2", ".env.example": "KEPT"})
    doc = b.go()
    text = b.text(doc)
    assert "credentials.json" not in text and "MARKER" not in text and "KEPT" in text
    assert b.entry(doc)["removed"] == ["conf/.env.py", "credentials.json"] and "credentials.json" not in b.entry(doc)["files"]


@LINUX
def test_a_link_whose_name_is_not_text_is_left_out_too(b, tmp_path):
    (tmp_path / "out.py").write_text("OUTSIDE", encoding="utf-8")
    os.symlink(os.fsencode(tmp_path / "out.py"), os.fsencode(b.repo) + b"/\xff.py")
    commit(b.repo, {})
    doc = b.go()
    assert "OUTSIDE" not in b.text(doc) and len(b.entry(doc)["removed"]) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_a_tracked_symlink_is_left_out_and_listed(b, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("OUTSIDE", encoding="utf-8")
    (b.repo / "x.py").symlink_to(outside / "x.py")
    (b.repo / "dir").symlink_to(outside)
    commit(b.repo, {})
    doc = b.go()
    assert "OUTSIDE" not in b.text(doc) and b.entry(doc)["removed"] == ["dir", "x.py"]
    assert (outside / "x.py").read_text(encoding="utf-8") == "OUTSIDE"


def test_a_subfolder_keeps_paths_from_the_root(b):
    doc = b.go(folder="app")
    assert sorted(b.entry(doc)["files"]) == ["app/ação.py", "app/b.py"] and "print('one')" not in b.text(doc)
    commit(b.repo, {"app/b.py": "changed"})
    assert documents.freshness(b.repo, b.entry(doc))["changed"] == 1


def imports(*resolved):
    return [{"from": "a.py", "specifier": "x", "resolved": r} for r in resolved]


@pytest.mark.parametrize("found,folder,unlinked", [
    (imports(False, False), "", True), (imports(False, True), "", False), ([], "", False), (None, "", False),
    (imports(False), "lone", False)])                      # one file has no other to be linked to
def test_a_document_says_when_no_import_was_linked(b, found, folder, unlinked):
    commit(b.repo, {"lone/x.py": ""})
    if found is not None:
        b.mp.setenv("FAKE_IMPORTS", json.dumps(found))
    assert b.entry(b.go(folder=folder))["unlinked"] is unlinked


@pytest.mark.parametrize("mode,state,reason", [
    ("fail", "failed", "Cannot read"), ("crash", "failed", "out of memory"), ("hang", "failed", "Stopped after 1 s"), ("cancel", "cancelled", ""),
    ("empty", "failed", analysisrun.NO_FILES), ("nopage", "failed", analysisrun.NO_PAGE)])
def test_failure_timeout_and_cancel_keep_the_previous_document(b, monkeypatch, mode, state, reason):
    doc, was = b.go(), head(b.repo)
    before = b.text(doc)
    commit(b.repo, {"a.py": "new"})
    b.mode("hang" if mode == "cancel" else mode)
    if mode == "hang":
        monkeypatch.setattr(analysisrun, "TIMEOUT_S", 1)
    b.go(wait=False)
    if mode == "cancel":
        b.started(2)
        assert b.runs.cancel(str(b.repo), doc) is True
    assert b.runs.wait(doc, 20)
    e = b.entry(doc)
    assert (e["run"]["state"], e["commit"]) == (state, was) and reason in e["run"]["reason"] and b.text(doc) == before
    assert not (set(analysisrun.PRIVATE) - {"path"}) & set(e["run"])          # nothing about processes stays
    b.clean()


def test_the_reason_is_short_and_says_no_secret_nor_temporary_path(b):
    b.mode("fail")
    r = b.entry(b.go())["run"]["reason"]
    assert len(r) <= 300 and "hunter2" not in r and str(b.home) not in r


def test_exit_zero_without_a_page_is_a_failure(b):
    b.mode("nopage")
    e = b.entry(b.go())
    assert e["run"]["state"] == "failed" and e["run"]["reason"] == analysisrun.NO_PAGE and "commit" not in e


def test_a_folder_that_left_the_commit_is_a_failure(b):
    e = b.entry(b.go(folder="gone"))
    assert e["run"]["state"] == "failed" and e["run"]["reason"] == analysisrun.NO_FOLDER
    b.clean()


def test_an_archify_that_cannot_run_is_a_failure(b):
    (archify.folder(b.home) / "extra").write_text("", encoding="utf-8")
    e = b.entry(b.go())
    assert e["run"]["state"] == "failed" and e["run"]["reason"] == archify.CHANGED
    b.clean()


def test_cancelling_a_waiting_run_never_starts_it(b):
    b.hold()
    one, two = b.go(wait=False), b.go(folder="app", wait=False)
    b.started(1)
    assert b.runs.cancel(str(b.repo), two) is True and b.runs.wait(two, 1)
    assert b.entry(two)["run"]["state"] == "cancelled" and b.runs.cancel(str(b.repo), two) is False
    b.release()
    assert b.runs.wait(one, 20) and b.logged() == ["start", "end"] and b.entry(one)["commit"]


def test_the_same_document_twice_is_refused(b):
    b.hold()
    doc = b.go(wait=False)
    with pytest.raises(ValueError, match=analysisrun.BUSY):
        b.go(wait=False)
    b.release()
    assert b.runs.wait(doc, 20) and b.go() == doc          # and once it ended it can be asked again


def test_two_projects_with_the_same_language_and_folder_do_not_mix(b, tmp_path):
    other = make_repo(tmp_path / "two" / "repo", {"z.py": "9"})
    b.hold()
    a, z = b.go(wait=False), b.go(repo=other, wait=False)
    b.started(1)
    assert a != z and b.runs.cancel(str(b.repo), z) is False
    assert b.runs.cancel(str(b.repo), a) is True and b.runs.wait(a, 20)
    b.release()
    assert b.runs.wait(z, 20)
    assert b.entry(a)["run"]["state"] == "cancelled" and "commit" not in b.entry(a)
    assert b.entry(z, other)["commit"] == head(other) and b.entry(z, other)["files"] == ["z.py"]
    b.clean(b.repo, other)


# ---------------------------------------------------------------- after a restart
def left_behind(b, **kw):
    """What a server that died in the middle of a run leaves: a process with a child, the copy of the commit, a temporary folder."""
    doc = b.go()                                           # there already was a document
    tmp, work = archify.make_tmp(), b.store.work(str(b.repo), "abcd") / "repo"
    _g(b.repo, "worktree", "add", "-q", "--detach", str(work), "HEAD")
    p = subprocess.Popen([sys.executable, "-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']); time.sleep(60)"],
                         start_new_session=True)
    b.store.set_run(str(b.repo), doc, {"state": "running", "reason": "", "lang": "py", "folder": "", "path": str(b.repo), "tmp": str(tmp), "work": str(work),
                                       "pid": p.pid, "pid_start": procs.process_start(p.pid), "owner": 2 ** 22 + 1, "owner_start": "1", **kw})
    return doc, p, tmp, work


@LINUX
def test_a_restart_ends_the_old_process_and_cleans_up(b):
    doc, p, _, _ = left_behind(b)
    b.new().recover()
    p.wait(5)
    assert not procs.group_alive(p.pid)
    e = b.entry(doc)
    assert e["run"]["state"] == "interrupted" and e["run"]["reason"] == analysisrun.INTERRUPTED and b.text(doc)
    b.clean()


@LINUX
def test_another_living_chief_is_left_alone(b):
    doc, p, tmp, work = left_behind(b, owner=os.getpid(), owner_start=procs.process_start(os.getpid()))
    try:
        b.new().recover()
        assert p.poll() is None and tmp.is_dir() and work.is_dir() and b.entry(doc)["run"]["state"] == "running"
        with pytest.raises(ValueError, match=analysisrun.BUSY):
            b.new().start(str(b.repo), "py", "")            # the other one is making this very document
    finally:
        procs.kill_group(p.pid, 0)
        p.wait(5)


@LINUX
def test_a_reused_pid_is_not_killed(b):
    doc, p, _, _ = left_behind(b, pid_start="1")
    try:
        b.new().recover()
        assert p.poll() is None and b.entry(doc)["run"]["state"] == "interrupted"
        b.clean()
    finally:
        procs.kill_group(p.pid, 0)
        p.wait(5)


def test_recovery_never_removes_what_is_not_its_own(b, tmp_path):
    mine = tmp_path / "mine"
    mine.mkdir()
    doc = b.go()
    b.store.set_run(str(b.repo), doc, {"state": "waiting", "lang": "py", "folder": "", "path": str(b.repo), "tmp": str(mine), "work": str(mine)})
    b.new().recover()
    assert mine.is_dir() and b.entry(doc)["run"]["state"] == "interrupted"


def test_a_run_that_cannot_be_settled_does_not_stop_the_recovery_of_the_others(b, monkeypatch, capsys):
    ids = [b.go(), b.go(folder="app")]
    for d in ids:
        b.store.set_run(str(b.repo), d, {"state": "running", "lang": "py", "folder": "", "path": str(b.repo)})
    first, real = b.store.runs()[0]["id"], b.store.set_run

    def full_disk(path, id, run):
        if id == first:
            raise OSError("no space left")
        real(path, id, run)
    monkeypatch.setattr(b.store, "set_run", full_disk)
    b.new().recover()
    other = next(d for d in ids if d != first)
    assert b.entry(other)["run"]["state"] == "interrupted" and "no space left" in capsys.readouterr().err


def test_recovery_leaves_the_runs_of_this_server_alone(b):
    b.hold()
    one, two = b.go(wait=False), b.go(folder="app", wait=False)
    b.started(1)
    b.runs.recover()                                       # asked between opening the port and the recovery
    assert b.entry(one)["run"]["state"] == "running" and b.entry(two)["run"]["state"] == "waiting"
    b.release()
    assert b.runs.wait(two, 20) and b.entry(one)["commit"] and b.entry(two)["commit"]


def test_a_thread_that_cannot_start_leaves_nothing_busy(b):
    def no_thread(**kw):
        raise RuntimeError("can't start new thread")
    runs = analysisrun.Runs(b.home, b.store, chief.secret_paths, spawn=no_thread)
    doc = runs.start(str(b.repo), "py", "")
    assert b.entry(doc)["run"]["state"] == "failed" and runs.wait(doc, 0) and b.go() == doc
