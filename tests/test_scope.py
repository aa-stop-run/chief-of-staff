"""Scope check helpers: which earlier open requests a new request must be compared with."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import scope  # noqa: E402


def _req(id, **over):
    f = {"id": id, "project": "LexIA", "kind": "fix", "status": "working", "stage": "plan",
         "created": "2026-12-01T00:00:00", "title": f"title {id}", "desc": f"desc {id}"}
    f.update(over)
    return f


def test_only_earlier_requests_of_the_same_project_are_candidates():
    a = _req("a", created="2026-12-03T21:26:20")
    b = _req("b", created="2026-12-03T21:26:20")          # same second, later in the list
    other = _req("c", project="Outro", created="2026-12-01T00:00:00")
    fs = [a, b, other]
    assert [x["id"] for x in scope.candidates(b, fs, lambda f: False)] == ["a"]
    assert scope.candidates(a, fs, lambda f: False) == []


def test_excluded_kinds_and_parts_are_never_candidates():
    new = _req("n", created="2026-12-18T10:00:00")
    olds = [_req(k, kind=k) for k in ("analysis", "ship", "release")] + [
        _req("p", part="t1"), _req("i", integration=True), _req("s", scope_skip=True)]
    assert scope.candidates(new, olds + [new], lambda f: False) == []


def test_done_counts_only_until_it_landed():
    x = _req("x", status="done")
    new = _req("n", created="2026-12-18T10:00:00")
    assert scope.candidates(new, [x, new], lambda f: False) == [x]
    assert scope.candidates(new, [x, new], lambda f: True) == []
    assert scope.candidates(new, [_req("c", status="cancelled"), new], lambda f: False) == []


def test_new_request_not_in_list_and_cap():
    new = _req("n", created="2026-12-18T10:00:00")
    fs = [_req(f"r{i}", created=f"2026-12-02T00:00:{i:02d}") for i in range(20)]
    got = scope.candidates(new, fs, lambda f: False)
    assert len(got) == scope.MAX_CANDIDATES
    assert [x["id"] for x in got] == [f"r{i}" for i in range(5, 20)]   # the most recent ones, oldest first


@pytest.mark.parametrize("text, want", [
    ('{"decision": "independent"}', {"decision": "independent"}),
    ('{"decision": "same", "request": "x1", "reason": "r"}', {"decision": "same", "requests": ["x1"], "reason": "r"}),
    ('{"decision": "overlap", "requests": ["x1", "x2"], "reason": "r"}',
     {"decision": "overlap", "requests": ["x1", "x2"], "reason": "r"}),
    ('{"decision": "same"}', None), ('{"decision": "maybe"}', None), ("not json", None),
    ('{"decision": "overlap", "requests": [3]}', None)])
def test_read_decision(tmp_path, text, want):
    p = tmp_path / "scope.json"
    p.write_text(text, encoding="utf-8")
    assert scope.read_decision(p) == want


def test_read_decision_missing_file(tmp_path):
    assert scope.read_decision(tmp_path / "nope.json") is None


def test_render_lists_each_candidate_with_its_files_capped():
    text = scope.render_open_requests([_req("x1", title="B1 proxy")],
                                      lambda f: [f"f{i}.py" for i in range(50)], "en")
    assert "x1" in text and "B1 proxy" in text and "f39.py" in text and "f40.py" not in text


def _git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(cwd), *args],
                       capture_output=True, text=True, check=True)
    return r.stdout


@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "base.txt").write_text("b")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    return repo


def _commit_on_branch(repo, branch, rel):
    """A commit on `branch` (created from main) adding `rel`, leaving main checked out."""
    _git(repo, "branch", branch, "main")
    wt = repo.parent / ("tmpwt-" + branch.replace("/", "-"))
    _git(repo, "worktree", "add", str(wt), branch)
    (wt / rel).parent.mkdir(parents=True, exist_ok=True)
    (wt / rel).write_text("x")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-m", "work")
    _git(repo, "worktree", "remove", "--force", str(wt))


def _worktree(repo, fid):
    work = repo.parent / f"req-{fid}" / "work"
    work.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", str(work), f"feat/{fid}")
    return work


def test_touched_files_from_branch_and_uncommitted_worktree(git_repo):
    repo, fid = git_repo, "x-1"
    _commit_on_branch(repo, f"feat/{fid}", "gateway/proxy.py")
    work = _worktree(repo, fid)
    (work / "services" / "leads.py").parent.mkdir(parents=True)
    (work / "services" / "leads.py").write_text("x")
    got = scope.touched_files({"id": fid}, repo, work.parent)
    assert got == ["gateway/proxy.py", "services/leads.py"]


def test_touched_files_falls_back_to_paths_cited_in_the_plan(git_repo, tmp_path):
    (git_repo / "README.md").write_text("x")
    d = tmp_path / "req"
    d.mkdir()
    (d / "plan.md").write_text("Change `README.md` and ghost/none.py")
    assert scope.touched_files({"id": "nope"}, git_repo, d) == ["README.md"]


def test_touched_files_never_raises_outside_a_repo(tmp_path):
    assert scope.touched_files({"id": "x"}, tmp_path / "missing", tmp_path) == []


def test_touched_files_caps_at_max_files(git_repo):
    fid = "x-2"
    _commit_on_branch(git_repo, f"feat/{fid}", "a.py")
    work = _worktree(git_repo, fid)
    for i in range(scope.MAX_FILES + 5):
        (work / f"f{i:03d}.py").write_text("x")
    assert len(scope.touched_files({"id": fid}, git_repo, work.parent)) == scope.MAX_FILES


def test_cited_paths_reject_absolute_and_parent_segments(git_repo, tmp_path):
    (tmp_path / "secret.txt").write_text("x")
    (git_repo / "ok.py").write_text("x")
    d = tmp_path / "req"
    d.mkdir()
    (d / "plan.md").write_text(f"`../secret.txt` `{tmp_path.as_posix()}/secret.txt` `ok.py`")
    assert scope.touched_files({"id": "nope"}, git_repo, d) == ["ok.py"]
