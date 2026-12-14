"""«Install on this server»: bring a project's checkout up to date with its upstream (fast-forward only) and install it
(`docker compose up -d --build`, or the project's own command from projects.json). Real git repositories in a temporary
folder, with a local bare repository as the remote; the install step itself is a recorded fake."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dockerstack  # noqa: E402
import install  # noqa: E402
from test_chief_actions import _repo  # noqa: E402


def _g(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def _commit(cwd, name, text, msg):
    (Path(cwd) / name).write_text(text, encoding="utf-8")
    _g(cwd, "add", "-A")
    _g(cwd, "commit", "-q", "-m", msg)


class R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class Runner:
    """Stands in for subprocess.run for the install step; records every command."""

    def __init__(self, rc=0, out=" Container web-1  Started\n", exc=None):
        self.rc, self.out, self.exc, self.calls = rc, out, exc, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.exc:
            raise self.exc
        assert kw["stdin"] == subprocess.DEVNULL and kw["stderr"] == subprocess.STDOUT and "capture_output" not in kw
        kw["stdout"].write(self.out.encode("utf-8"))       # output goes to a file, never to a pipe
        return R(self.rc, None, None)


def inline(target, daemon=True):
    class T:
        def start(self):
            target()
    return T()


@pytest.fixture
def proj(tmp_path):
    """The server's checkout (with a compose file), its bare remote, and a second clone that stands for «another Chief»."""
    root = tmp_path / "proj"
    root.mkdir()
    _repo(root)
    _g(root, "branch", "-M", "main")
    _commit(root, "docker-compose.yml", "services: {}\n", "chore: compose")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    _g(root, "remote", "add", "origin", str(bare))
    _g(root, "push", "-q", "-u", "origin", "main")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
    _g(other, "config", "user.email", "o@example.com")
    _g(other, "config", "user.name", "Other")
    return root, other


def _push_from_other(other, n=1):
    for i in range(n):
        _commit(other, f"f{i}.py", f"x = {i}\n", f"feat: change {i}")
    _g(other, "push", "-q", "origin", "main")


# ---------------------------------------------------------------- configuration
def test_the_install_command_comes_from_projects_json_and_is_never_a_shell():
    entry, err = install.config_for({"install": {"Chief": {"command": "systemctl --user restart chief.service"}}}, "Chief")
    assert err == "" and entry["command"] == ["systemctl", "--user", "restart", "chief.service"]
    assert entry["timeout"] == install.COMMAND_TIMEOUT
    entry, err = install.config_for({"install": {"X": {"command": ["./deploy.sh", "--prod"], "timeout": 120}}}, "X")
    assert entry == {"command": ["./deploy.sh", "--prod"], "timeout": 120}
    assert install.config_for({}, "X") == ({}, "")
    assert install.config_for({"install": {"Y": {}}}, "X") == ({}, "")


@pytest.mark.parametrize("bad", [{"command": ""}, {"command": 3}, {"command": ["ok", ""]}, "make deploy", {"command": "x", "timeout": 99999}])
def test_an_invalid_install_entry_is_reported_not_run(bad):
    entry, err = install.config_for({"install": {"X": bad}}, "X")
    assert entry == {} and err.startswith("the install entry of this project in projects.json is invalid")


# ---------------------------------------------------------------- plan
def test_up_to_date_with_compose_rebuilds_and_changes_nothing(proj):
    root, _ = proj
    head = _g(root, "rev-parse", "HEAD")
    p = install.plan(root, {})
    assert p["ok"] and p["method"] == "compose" and p["behind"] == 0 and p["commits"] == []
    assert p["upstream"] == "origin/main" and p["branch"] == "main"
    assert p["commands"] == ["docker compose up -d --build"]
    assert p["expect"]["head"] == head and _g(root, "rev-parse", "HEAD") == head


def test_behind_the_upstream_the_plan_lists_the_commits_and_a_fast_forward(proj):
    root, other = proj
    _push_from_other(other, 2)
    head = _g(root, "rev-parse", "HEAD")
    p = install.plan(root, {})
    assert p["ok"] and p["behind"] == 2
    assert [c["subject"] for c in p["commits"]] == ["feat: change 1", "feat: change 0"]
    assert p["commands"][0].startswith("git merge --ff-only ") and p["commands"][1] == "docker compose up -d --build"
    assert _g(root, "rev-parse", "HEAD") == head                   # the plan only fetched


def test_a_local_commit_not_pushed_is_fine_but_a_diverged_branch_is_refused(proj):
    root, other = proj
    _commit(root, "local.md", "x\n", "docs: local")
    assert install.plan(root, {})["ok"]
    _push_from_other(other)
    p = install.plan(root, {})
    assert not p["ok"] and any("diverged" in x for x in p["problems"])


def test_uncommitted_changes_only_block_an_update(proj):
    root, other = proj
    (root / "docker-compose.yml").write_text("services: {web: {}}\n", encoding="utf-8")      # a tracked file
    assert install.plan(root, {})["ok"]                              # nothing to bring: installs the folder as it is
    _push_from_other(other)
    p = install.plan(root, {})
    assert not p["ok"] and any("uncommitted changes" in x for x in p["problems"])


def test_untracked_files_do_not_block(proj):
    root, other = proj
    (root / "docker-compose.override.yml").write_text("services: {}\n", encoding="utf-8")
    _push_from_other(other)
    assert install.plan(root, {})["ok"]


def test_without_compose_or_command_only_the_code_is_updated(proj):
    root, other = proj
    _g(root, "rm", "-q", "docker-compose.yml")
    _g(root, "commit", "-q", "-m", "chore: no compose")
    _g(root, "push", "-q")
    _g(other, "pull", "-q")
    p = install.plan(root, {})
    assert not p["ok"] and any(x.startswith("nothing to install") for x in p["problems"])
    _push_from_other(other)
    p = install.plan(root, {})
    assert p["ok"] and p["method"] == "" and len(p["commands"]) == 1


def test_a_configured_command_wins_over_compose(proj):
    root, _ = proj
    p = install.plan(root, {"command": ["systemctl", "--user", "restart", "x.service"], "timeout": 60})
    assert p["ok"] and p["method"] == "command" and p["commands"] == ["systemctl --user restart x.service"]
    assert p["expect"]["command"] == ["systemctl", "--user", "restart", "x.service"]


def test_a_config_error_is_a_problem(proj):
    root, _ = proj
    p = install.plan(root, {}, config_error="the install entry of this project in projects.json is invalid: x")
    assert not p["ok"] and "invalid" in p["problems"][0]


def test_no_upstream_installs_the_folder_as_it_is(proj):
    root, _ = proj
    _g(root, "branch", "--unset-upstream")
    p = install.plan(root, {})
    assert p["ok"] and p["upstream"] == "" and p["commands"] == ["docker compose up -d --build"]
    assert any("no upstream" in n for n in p["notes"])


def test_a_deleted_remote_branch_is_a_problem_not_an_install_as_is(proj, tmp_path):
    root, _ = proj
    _g(root, "push", "-q", "origin", "main:other")
    _g(root, "branch", "-q", "-u", "origin/other")
    _g(tmp_path / "remote.git", "branch", "-D", "other")
    p = install.plan(root, {})
    assert not p["ok"] and any("could not compare" in x for x in p["problems"])


def test_a_real_install_command_with_a_background_child_does_not_hang(proj):
    """The output goes to a file: a child left running in the background holds no pipe the Chief waits on."""
    root, _ = proj
    code = "import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); print('started')"
    entry = {"command": [sys.executable, "-c", code], "timeout": 20}
    ins = install.Installer(spawn=inline)
    p = install.plan(root, entry)
    ins.start(root, p, p["expect"])
    last = ins.status(root)["last"]
    assert last["ok"] and "started" in last["output"] and ins.busy(root) is None


def test_a_double_click_says_it_is_already_installing(proj):
    root, _ = proj
    p = install.plan(root, {})
    ins = install.Installer(run=Runner(), docker=lambda: "docker", spawn=lambda target, daemon=True: type("T", (), {"start": lambda s: None})())
    ins.start(root, p, p["expect"])
    with pytest.raises(ValueError, match="already being installed"):
        ins.start(root, p, {"stale": True})


def test_install_and_docker_cannot_both_start_even_at_the_same_moment(proj):
    """Each side marks itself busy before asking the other, so whichever asks second sees the first."""
    root, _ = proj
    p = install.plan(root, {})
    stacks = dockerstack.Stacks(run=Runner(), docker=lambda: "docker", spawn=lambda target, daemon=True: type("T", (), {"start": lambda s: None})())
    ins = install.Installer(run=Runner(), docker=lambda: "docker", spawn=inline, other_busy=stacks.busy)
    stacks.blocked = lambda key: ins.busy(key) if key != "probe" else None
    real = ins.other_busy
    ins.other_busy = lambda key: (stacks._busy.__setitem__(key, "up"), real(key))[1]     # docker «up» arrives meanwhile
    with pytest.raises(ValueError, match="Docker services are being changed"):
        ins.start(root, p, p["expect"])
    assert ins.busy(root) is None                     # the refused install released the project


def test_a_detached_head_is_refused(proj):
    root, _ = proj
    _g(root, "checkout", "-q", "--detach")
    p = install.plan(root, {})
    assert not p["ok"] and any("detached" in x for x in p["problems"])


def test_a_folder_that_is_not_a_repository_is_refused(tmp_path):
    p = install.plan(tmp_path, {})
    assert not p["ok"] and any("not a git repository" in x for x in p["problems"])


# ---------------------------------------------------------------- run
def _installer(runner, **kw):
    return install.Installer(run=runner, docker=lambda: "docker", spawn=inline, **kw)


def test_confirming_fast_forwards_then_rebuilds_in_the_project_folder(proj):
    root, other = proj
    _push_from_other(other)
    runner, done = Runner(), []
    ins = _installer(runner, on_done=done.append)
    p = install.plan(root, {})
    ins.start(root, p, p["expect"])
    assert _g(root, "rev-parse", "HEAD") == _g(other, "rev-parse", "HEAD")
    cmd, kw = runner.calls[0]
    assert cmd == ["docker", "compose", "up", "-d", "--build"] and kw["cwd"] == str(root) and kw["timeout"] == install.BUILD_TIMEOUT
    last = ins.status(root)["last"]
    assert last["ok"] and last["method"] == "compose" and any("fast-forwarded" in s for s in last["steps"])
    assert ins.status(root)["busy"] is None and done == [str(root)]


def test_the_configured_command_runs_without_a_shell(proj):
    root, _ = proj
    runner = Runner(out="restarted\n")
    ins = _installer(runner)
    entry = {"command": ["systemctl", "--user", "restart", "x.service"], "timeout": 60}
    p = install.plan(root, entry)
    ins.start(root, p, p["expect"])
    cmd, kw = runner.calls[0]
    assert cmd == entry["command"] and kw["cwd"] == str(root) and kw["timeout"] == 60 and not kw.get("shell")
    assert ins.status(root)["last"]["ok"]


def test_a_plan_that_changed_since_it_was_shown_is_refused(proj):
    root, other = proj
    p = install.plan(root, {})
    _push_from_other(other)
    runner = Runner()
    with pytest.raises(ValueError, match="changed since the plan was shown"):
        _installer(runner).start(root, install.plan(root, {}), p["expect"])
    assert runner.calls == []


def test_a_plan_with_problems_is_refused(proj):
    root, _ = proj
    _g(root, "checkout", "-q", "--detach")
    p = install.plan(root, {})
    with pytest.raises(ValueError):
        _installer(Runner()).start(root, p, p["expect"])


def test_a_failed_install_is_reported_with_its_output(proj):
    root, _ = proj
    ins = _installer(Runner(rc=1, out="failed to solve: pip install\n"))
    p = install.plan(root, {})
    ins.start(root, p, p["expect"])
    last = ins.status(root)["last"]
    assert not last["ok"] and "failed to solve" in last["output"]


def test_an_install_step_that_cannot_run_never_leaves_the_project_busy(proj):
    root, _ = proj
    ins = _installer(Runner(exc=subprocess.TimeoutExpired("docker", 5)))
    p = install.plan(root, {})
    ins.start(root, p, p["expect"])
    st = ins.status(root)
    assert st["busy"] is None and not st["last"]["ok"] and "took too long" in st["last"]["output"]


def test_a_failed_fast_forward_stops_before_installing(proj, monkeypatch):
    root, other = proj
    _push_from_other(other)
    runner = Runner()
    ins = _installer(runner)
    p = install.plan(root, {})
    real = install._git
    monkeypatch.setattr(install, "_git", lambda cwd, *a, **k: (1, "", "fatal: Not possible to fast-forward") if a[:1] == ("merge",) else real(cwd, *a, **k))
    ins.start(root, p, p["expect"])
    last = ins.status(root)["last"]
    assert not last["ok"] and "fast-forward" in last["output"] and runner.calls == []


def test_one_install_at_a_time_and_never_while_docker_is_being_changed(proj):
    root, _ = proj
    p = install.plan(root, {})
    held = []
    ins = install.Installer(run=Runner(), docker=lambda: "docker", spawn=lambda target, daemon=True: type("T", (), {"start": lambda s: held.append(target)})())
    ins.start(root, p, p["expect"])
    assert ins.busy(root) == "compose"
    with pytest.raises(ValueError, match="already being installed"):
        ins.start(root, p, p["expect"])
    held[0]()
    assert ins.busy(root) is None
    blocked = install.Installer(run=Runner(), docker=lambda: "docker", spawn=inline, other_busy=lambda path: "up")
    with pytest.raises(ValueError, match="Docker services are being changed"):
        blocked.start(root, p, p["expect"])


def test_compose_install_needs_docker(proj):
    root, _ = proj
    p = install.plan(root, {})
    ins = install.Installer(run=Runner(), docker=lambda: None, spawn=inline)
    with pytest.raises(ValueError, match="Docker is not installed"):
        ins.start(root, p, p["expect"])


# ---------------------------------------------------------------- with «Docker services»
def test_docker_start_and_stop_wait_while_the_project_is_being_installed(proj):
    root, _ = proj
    stacks = dockerstack.Stacks(run=lambda cmd, **kw: R(1, "", ""), docker=lambda: "docker", spawn=inline)
    stacks.blocked = lambda key: "compose"
    with pytest.raises(ValueError, match="being installed"):
        stacks.start(root, "up")
    assert stacks.busy(root) is None


def test_after_an_install_the_docker_state_is_read_again(proj):
    root, _ = proj
    calls = []
    stacks = dockerstack.Stacks(run=lambda cmd, **kw: calls.append(cmd) or R(0, "web\n" if "config" in cmd else ""), docker=lambda: "docker")
    stacks.status(root)
    n = len(calls)
    stacks.status(root)
    assert len(calls) == n                    # cached
    stacks.invalidate(root)
    stacks.status(root)
    assert len(calls) > n


def test_a_container_started_from_another_folder_blocks_a_compose_install(proj):
    root, _ = proj
    clash = [{"name": "fcporto-tracker", "folder": "/home/u/docker/fcporto-tracker", "state": "running"}]
    p = install.plan(root, {}, conflicts=lambda path: clash)
    assert not p["ok"] and any("fcporto-tracker" in x and "/home/u/docker/fcporto-tracker" in x and "install command" in x
                               for x in p["problems"])
    p = install.plan(root, {"command": ["./deploy.sh"], "timeout": 60}, conflicts=lambda path: clash)
    assert p["ok"]                                    # with its own command the project says where it really runs


@pytest.mark.parametrize("rc", [0, 1])
def test_the_result_says_when_the_install_started(proj, rc):
    root, _ = proj
    before, at_run = time.time(), []
    runner = Runner(rc=rc)
    ins = _installer(lambda cmd, **kw: at_run.append(time.time()) or runner(cmd, **kw))
    p = install.plan(root, {})
    ins.start(root, p, p["expect"])
    last = ins.status(root)["last"]
    assert before <= last["started"] <= at_run[0] <= last["at"]
