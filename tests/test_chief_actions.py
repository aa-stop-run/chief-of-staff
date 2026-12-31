import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chief  # noqa: E402


def test_visible_projects_hides_configured_domains():
    projs = [{"name": "A", "domain": "banking"}, {"name": "B", "domain": "home"}, {"name": "C", "domain": ""},
             {"name": "D", "domain": "Banking"}]
    assert [p["name"] for p in chief.visible_projects(projs, ["banking"])] == ["B", "C"]
    assert len(chief.visible_projects(projs, [])) == 4


def test_hidden_projects_cannot_receive_workers(monkeypatch):
    monkeypatch.setattr(chief, "load_projects", lambda: chief.visible_projects(
        [{"name": "Hidden", "slug": "hidden", "path": "x", "domain": "banking", "hub": None}], ["banking"]))
    with pytest.raises(SystemExit):
        chief.find("hidden", chief.load_projects())


def test_stop_worker_validates_id_and_never_raises(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a[0]))
    assert chief.stop_worker("../evil") is False and calls == []
    assert chief.stop_worker("548db498") is True and calls == [["claude", "stop", "548db498"]]

    def boom(*a, **k):
        raise OSError("no claude")

    monkeypatch.setattr(subprocess, "run", boom)
    assert chief.stop_worker("548db498") is False


def _repo(tmp_path):
    def g(*a):
        return subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True, check=True).stdout
    g("init", "-q")
    g("config", "user.email", "t@t.t")
    g("config", "user.name", "Test")
    (tmp_path / "base.txt").write_text("base", encoding="utf-8")
    g("add", "-A")
    g("commit", "-q", "-m", "base")
    return g


def test_commit_worktree_commits_tracked_and_new_files(tmp_path):
    g = _repo(tmp_path)
    (tmp_path / "base.txt").write_text("changed", encoding="utf-8")
    (tmp_path / "new.py").write_text("print(1)", encoding="utf-8")
    ok, info = chief.commit_worktree(tmp_path, "feat: x\n\nbody")
    assert ok and len(info) >= 7
    assert g("log", "-1", "--format=%s").strip() == "feat: x"
    assert g("status", "--porcelain").strip() == ""
    assert "new.py" in g("show", "--stat", "--format=", "HEAD")


def test_commit_worktree_with_nothing_to_commit_is_ok_and_makes_no_commit(tmp_path):
    g = _repo(tmp_path)
    ok, info = chief.commit_worktree(tmp_path, "feat: nothing")
    assert ok and "no changes" in info
    assert g("rev-list", "--count", "HEAD").strip() == "1"


def _no_identity(tmp_path, monkeypatch):
    """A repo where git cannot work out who is committing (a fresh server account): no config, no global file."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(k, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()

    def g(*a):
        return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout
    g("init", "-q")
    g("config", "user.useConfigOnly", "true")            # what a server without an fqdn does: refuse to guess
    (repo / "a.txt").write_text("x", encoding="utf-8")
    return repo, g


def test_commit_worktree_commits_even_when_git_has_no_identity(tmp_path, monkeypatch):
    repo, g = _no_identity(tmp_path, monkeypatch)
    ok, info = chief.commit_worktree(repo, "feat: x")
    assert ok, info
    assert g("log", "-1", "--format=%an <%ae>").strip() == "Chief <chief@localhost>"


def test_commit_worktree_leaves_the_projects_config_alone(tmp_path, monkeypatch):
    repo, g = _no_identity(tmp_path, monkeypatch)
    assert chief.commit_worktree(repo, "feat: x")[0]
    for key in ("user.name", "user.email"):
        assert subprocess.run(["git", "-C", str(repo), "config", "--local", "--get", key], capture_output=True).returncode == 1


def test_commit_worktree_keeps_the_identity_git_already_has(tmp_path):
    g = _repo(tmp_path)                                   # configured as Test <t@t.t>
    (tmp_path / "new.py").write_text("print(1)", encoding="utf-8")
    assert chief.commit_worktree(tmp_path, "feat: y")[0]
    assert g("log", "-1", "--format=%an <%ae>").strip() == "Test <t@t.t>"


def test_commit_worktree_rejects_non_git_folder_and_reports_failures(tmp_path):
    ok, info = chief.commit_worktree(tmp_path / "does-not-exist", "m")
    assert not ok and info
    ok, info = chief.commit_worktree(tmp_path, "m")           # a folder that is not a git repository
    assert not ok


class _Run:
    def __init__(self, out):
        self.stdout, self.stderr, self.returncode = out, "", 0


def test_launch_curator_starts_inside_the_vault_and_returns_the_session_id(monkeypatch, tmp_path):
    monkeypatch.setattr(chief, "VAULT", tmp_path)          # a vault that exists
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, cwd=kw.get("cwd"))
        return _Run("backgrounded · abc12345")

    monkeypatch.setattr(subprocess, "run", fake_run)
    w = chief.launch_curator("do the curation")
    assert w["id"] == "abc12345"
    assert Path(seen["cwd"]) == tmp_path                        # its edits are plain edits of its own folder, not of an added one
    assert "--bg" in seen["cmd"] and seen["cmd"][-1] == "do the curation" and "--add-dir" not in seen["cmd"]
    assert seen["cmd"][seen["cmd"].index("--settings") + 1] == chief.BG_NO_ISOLATION      # the curator edits the vault itself, not a worktree copy


def test_launch_curator_reports_a_failed_start(monkeypatch, tmp_path):
    monkeypatch.setattr(chief, "VAULT", tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Run("some error"))
    with pytest.raises(RuntimeError):
        chief.launch_curator("x")


def test_git_info_status_never_takes_the_index_lock(monkeypatch):
    calls = []

    class R:
        returncode = 0

        def __init__(self, out):
            self.stdout = out

    def fake_run(cmd, *a, **k):
        calls.append(list(cmd))
        return R("2024-01-01|msg" if "log" in cmd else "true")

    monkeypatch.setattr(chief.subprocess, "run", fake_run)
    chief.git_info("X")
    status = [c for c in calls if "status" in c]
    assert status and all("--no-optional-locks" in c and c.index("--no-optional-locks") < c.index("status") for c in status)


@pytest.mark.parametrize("models,efforts,want", [
    ({"sanitize": "haiku"}, {"sanitize": "high"}, ["--model", "haiku", "--effort", "high"]),
    ({"sanitize": "org/model:1"}, {}, ["--model", "org/model:1"]),
    ({"sanitize": "bad name; rm"}, {"sanitize": "turbo"}, []),
    ({"sanitize": 7}, {"sanitize": ["low"]}, []),
    (["haiku"], "high", []),
])
def test_the_sanitizer_gets_model_and_effort(monkeypatch, tmp_path, models, efforts, want):
    monkeypatch.setitem(chief.CFG, "phase_models", models)
    monkeypatch.setitem(chief.CFG, "phase_efforts", efforts)
    seen, recorded = {}, []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd) or _Run("backgrounded · abc12345"))
    monkeypatch.setattr(chief, "record_worker", recorded.append)
    chief.launch_sanitizer("check", tmp_path / "run")
    opts = seen["cmd"][:seen["cmd"].index("--")]
    got = [x for i, x in enumerate(opts) if x in ("--model", "--effort") or opts[i - 1] in ("--model", "--effort")]
    assert got == want and opts.count("--settings") == 1 and seen["cmd"][-1] == "check"
    assert recorded[0]["model"] == (want[1] if want else "default")
