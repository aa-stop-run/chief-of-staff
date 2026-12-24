"""«Install on this server»: bring a project's checkout up to date with its upstream (fast-forward only) and install it
(`docker compose up -d --build`, or the project's own command from projects.json). Real git repositories in a temporary
folder, with a local bare repository as the remote; the install step itself is a recorded fake."""
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dockerstack  # noqa: E402
import install  # noqa: E402
from i18n import translate  # noqa: E402
from installlog import InstallLog  # noqa: E402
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

    def __init__(self, rc=0, out=" Container web-1  Started\n", exc=None, config_rc=0):
        self.rc, self.out, self.exc, self.calls, self.config_rc = rc, out, exc, [], config_rc

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.exc:
            raise self.exc
        if cmd[1:] == ["compose", "config", "--quiet"]:     # asked after an `up` that failed: can the file be read?
            return R(self.config_rc, None, None)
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


CHECK = {"command": ["curl", "-fsS", "http://localhost:8000/health"], "timeout": 120}


def _entry(raw):
    return install.config_for({"install": {"X": raw}}, "X")


def test_verify_alone_is_valid():
    want = {"verify": CHECK}
    assert _entry({"verify": {"command": "curl -fsS http://localhost:8000/health"}}) == (want, "")
    assert _entry({"verify": {"command": CHECK["command"]}}) == (want, "")
    entry, err = _entry({"command": "make up", "verify": {"command": "curl x", "timeout": 10}})
    assert err == "" and entry == {"command": ["make", "up"], "timeout": install.COMMAND_TIMEOUT, "verify": {"command": ["curl", "x"], "timeout": 10}}
    assert _entry({"verify": {"command": "x", "timeout": 900}})[1] == ""


def test_the_current_entries_stay_valid():
    raw = {"command": ["bash", "-c", "x"], "timeout": 1800}
    assert _entry(raw) == (raw, "")


@pytest.mark.parametrize("bad,why", [
    ({"timeout": 600}, "«timeout» without «command»"), ({"timeout": 600, "verify": {"command": "x"}}, "«timeout» without «command»"),
    ({"verify": "curl x"}, "«verify» must be an object"), ({"verify": None}, "«verify» must be an object"), ({"verify": []}, "«verify» must be an object"),
    ({"verify": {}}, "«verify.command» must be"), ({"verify": {"command": ""}}, "«verify.command» must be"),
    ({"verify": {"command": ["a", ""]}}, "«verify.command» must be"), ({"verify": {"command": 'a "b'}}, "«verify.command»"),
    ({"verify": {"command": "x", "retries": 3}}, "unknown field: retries"),
    *(({"command": "x", "verify": {"command": "x", "timeout": t}}, "«verify.timeout» must be") for t in (9, 901, True, "60", 60.0))])
def test_an_invalid_verify_blocks_the_plan(proj, bad, why):
    root, _ = proj
    entry, err = _entry(bad)
    assert entry == {} and err.startswith("the install entry of this project in projects.json is invalid") and why in err
    p = install.plan(root, entry, config_error=err)
    assert not p["ok"] and err in p["problems"]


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


def test_the_plan_shows_the_verification(proj):
    root, _ = proj
    p = install.plan(root, {"verify": CHECK})
    assert p["ok"] and p["verify"] == {"command": "curl -fsS http://localhost:8000/health", "timeout": 120}
    assert p["expect"]["verify"] == CHECK and p["method"] == "compose"
    p = install.plan(root, {})
    assert p["verify"] is None and p["expect"]["verify"] == {}


def _only_code(proj):
    """The project without its compose file, and a new commit on the remote: installing it only updates the code."""
    root, other = proj
    _g(root, "rm", "-q", "docker-compose.yml")
    _g(root, "commit", "-q", "-m", "chore: no compose")
    _g(root, "push", "-q")
    _g(other, "pull", "-q")
    _push_from_other(other)
    return root


def test_a_project_of_only_code_is_not_verified_and_the_plan_says_so(proj):
    p = install.plan(_only_code(proj), {"verify": CHECK})
    assert p["ok"] and p["verify"] is None and p["expect"]["verify"] == {}
    (note,) = [n for n in p["notes"] if "verification does not run" in n]
    assert translate(note, "pt") != note


def test_a_changed_verify_refuses_the_confirmation(proj):
    root, _ = proj
    shown = install.plan(root, {"verify": CHECK})
    runner = Runner()
    for changed in ({"verify": {**CHECK, "timeout": 121}}, {"verify": {**CHECK, "command": ["true"]}}, {}):
        with pytest.raises(ValueError, match="changed since the plan was shown"):
            _installer(runner).start(root, install.plan(root, changed), shown["expect"])
    assert runner.calls == []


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
    clash = [{"name": "tracker-app", "folder": "/home/u/docker/tracker-app", "state": "running"}]
    p = install.plan(root, {}, conflicts=lambda path: clash)
    assert not p["ok"] and any("tracker-app" in x and "/home/u/docker/tracker-app" in x and "install command and a «verify»" in x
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


# ---------------------------------------------------------------- the way back
def _head(root):
    return _g(root, "rev-parse", "HEAD")


def _next(root, n):
    _commit(root, "app.py", f"v = {n}\n", f"feat: v{n}")
    return _head(root)


def _last(commit, **kw):
    return {"commit": commit, "branch": "main", "method": "compose", **kw}


UP = install.install_argv("compose", [])


def test_the_way_back_prefers_a_verified_commit(proj):
    root, _ = proj
    log = InstallLog()
    a = _head(root)
    log.mark(root, a, "verified")
    log.mark(root, _next(root, 1), "installed")
    c = _next(root, 2)
    log.mark(root, c, "failed")
    back = install.back_to(root, log, _last(c), UP)
    assert (back["commit"], back["state"], back["undone"]) == (a[:12], "verified", 2)
    assert back["step1"] == [f"cd {root}", f"git switch --detach {a[:12]}", "docker compose up -d --build"]
    assert back["step2"] == ["git switch main"] and back["at"] <= back["computed"]


def test_no_earlier_commit_is_known(proj):
    root, _ = proj
    log = InstallLog()
    log.mark(root, _head(root), "failed")
    assert install.back_to(root, log, _last(_head(root)), UP) is None


def test_a_commit_that_no_longer_exists_is_skipped(proj):
    root, _ = proj
    log = InstallLog()
    a = _head(root)
    log.mark(root, a, "installed")
    log.mark(root, "f" * 40, "verified")
    assert install.back_to(root, log, _last(_next(root, 1)), UP)["commit"] == a[:12]


@pytest.mark.parametrize("method,command,line", [("command", ["bash", "-c", "a && b"], "bash -c 'a && b'"),
                                                 ("compose", [], "docker compose up -d --build")])
def test_the_way_back_ends_with_the_install_command(proj, method, command, line):
    root, _ = proj
    log = InstallLog()
    log.mark(root, _head(root), "verified")
    back = install.back_to(root, log, _last(_next(root, 1)), install.install_argv(method, command))
    if sys.platform != "win32":
        assert back["step1"][-1] == line
        assert shlex.split(back["step1"][-1]) == install.install_argv(method, command)


def test_a_folder_with_spaces_is_quoted(tmp_path):
    root = tmp_path / "o meu projeto"
    root.mkdir()
    _repo(root)
    log = InstallLog()
    log.mark(root, _head(root), "verified")
    line = install.back_to(root, log, _last(_next(root, 1)), UP)["step1"][0]
    assert line != f"cd {root}" and str(root) in line


# ---------------------------------------------------------------- install, then verify
class Verifier:
    """Stands in for installverify.run; `during` runs inside it, like something that happens while the service is checked."""

    def __init__(self, ok=True, output="", during=None, exc=None, **kw):
        self.result = {"ok": ok, "output": output, "once": False, "cut": 0, **kw}
        self.during, self.exc, self.calls = during, exc, []

    def __call__(self, argv, cwd, timeout):
        self.calls.append((argv, cwd, timeout))
        if self.during:
            self.during()
        if self.exc:
            raise self.exc
        return dict(self.result)


VERIFY = {"verify": CHECK}


def _run(root, entry=VERIFY, runner=None, verifier=None, log=None, **kw):
    """One whole install of `root`: (the installer, its last result)."""
    ins = _installer(runner or Runner(), verifier=verifier or Verifier(), log=log or InstallLog(), **kw)
    p = install.plan(root, entry)
    ins.start(root, p, p["expect"])
    return ins, ins.status(root)["last"]


def _marks(log, root):
    return {c["commit"]: c["state"] for c in log.candidates(root, "")}


def test_a_verified_install(proj):
    root, _ = proj
    log, check, phases = InstallLog(), Verifier(), []
    seen = Verifier(during=lambda: phases.append((ins.status(root)["phase"], ins.busy(root))))
    ins = _installer(Runner(), verifier=seen, log=log)
    p = install.plan(root, VERIFY)
    ins.start(root, p, p["expect"])
    st = ins.status(root)
    assert seen.calls == [(CHECK["command"], str(root), 120)] and check.calls == []
    assert phases == [("verifying", "compose")] and st["phase"] == "" and st["busy"] is None
    last = st["last"]
    assert last["ok"] and last["state"] == "verified" and last["commit"] == _head(root) and last["branch"] == "main"
    assert last["moved"] is False and last["dirty"] is False and last["back"] is None and "Started" in last["output"]
    assert _marks(log, root) == {_head(root): "verified"} and log.last(root) == last


def test_without_a_verification_it_is_installed_and_says_it_was_not_verified(proj):
    root, _ = proj
    log, check = InstallLog(), Verifier()
    _, last = _run(root, {}, verifier=check, log=log)
    assert last["ok"] and last["state"] == "unverified" and check.calls == [] and last["moved"] is False
    assert _marks(log, root) == {_head(root): "installed"}


def test_a_failed_verification_says_what_to_go_back_to(proj):
    root, _ = proj
    log = InstallLog()
    a = _head(root)
    _run(root, log=log)
    c = _next(root, 1)
    (root / "app.py").write_text("v = 9\n", encoding="utf-8")
    done = []
    _, last = _run(root, log=log, verifier=Verifier(ok=False, output="503", once=True, cut=10), on_done=done.append)
    assert not last["ok"] and last["state"] == "verify-failed" and last["output"] == "503" and last["once"] and last["cut"] == 10
    assert last["back"]["commit"] == a[:12] and last["back"]["state"] == "verified" and last["back"]["undone"] == 1
    assert last["dirty"] is True and done == [str(root)]
    assert _head(root) == c and _marks(log, root) == {a: "verified"}                 # nothing went back by itself


def test_the_status_never_runs_git(proj, monkeypatch):
    root, _ = proj
    ins, _ = _run(root, verifier=Verifier(ok=False))
    monkeypatch.setattr(install, "_git", lambda *a, **k: pytest.fail("git ran"))
    assert ins.status(root)["last"]["state"] == "verify-failed"


def test_a_failed_install_never_verifies_nor_marks(proj):
    root, _ = proj
    log, check = InstallLog(), Verifier()
    _run(root, log=log)
    a = _head(root)
    _, last = _run(root, log=log, runner=Runner(rc=1, out="no space"), verifier=check)
    assert last["state"] == "failed" and check.calls == [] and _marks(log, root) == {a: "verified"}
    _next(root, 1)
    _run(root, log=log, runner=Runner(rc=1), verifier=check)
    assert check.calls == [] and _marks(log, root) == {a: "verified"} and log.last(root)["state"] == "failed"


def test_a_failed_fast_forward_changes_no_history(proj, monkeypatch):
    root, other = proj
    _push_from_other(other)
    log, real = InstallLog(), install._git
    monkeypatch.setattr(install, "_git", lambda cwd, *a, **k: (1, "", "no") if a[:1] == ("merge",) else real(cwd, *a, **k))
    _, last = _run(root, log=log)
    assert last["state"] == "failed" and log.candidates(root, "") == [] and log.last(root)["state"] == "failed"


def test_the_first_merge_of_an_install_keeps_the_head_before_it(proj):
    root, other = proj
    before = _head(root)
    _push_from_other(other)
    _, last = _run(root, verifier=Verifier(ok=False))
    assert last["back"]["commit"] == before[:12] and last["back"]["state"] == "before"


def test_a_secret_in_the_output_is_hidden(proj, tmp_path):
    root, _ = proj
    code = "print('password=hunter22'); raise SystemExit(1)"
    path = tmp_path / "installs.json"
    ins = _installer(Runner(out="token=abcdef123456"), log=InstallLog(path))
    ins._verifier = lambda argv, cwd, timeout: install.installverify.run(argv, cwd, 2)
    p = install.plan(root, {"verify": {"command": [sys.executable, "-c", code], "timeout": 10}})
    ins.start(root, p, p["expect"])
    assert "[secret]" in ins.status(root)["last"]["output"]
    text = path.read_text(encoding="utf-8")
    assert "hunter22" not in text and "abcdef123456" not in text


@pytest.mark.parametrize("when", ["install", "verification", "after"])
def test_a_restart_never_shows_the_previous_result(proj, tmp_path, when):
    root, _ = proj
    path = tmp_path / "installs.json"
    _run(root, log=InstallLog(path))                                    # the previous result: verified
    a, b = _head(root), _next(root, 1)
    seen = []

    def restart():
        """A second Chief on the same file, while the first one is in the middle of it."""
        seen.append(install.Installer(log=InstallLog(path)).status(root))
    runner = Runner()
    run = (lambda cmd, **kw: restart() or runner(cmd, **kw)) if when == "install" else runner
    _run(root, runner=run, log=InstallLog(path), verifier=Verifier(ok=False, output="503", during=restart if when == "verification" else None))
    if when == "after":
        restart()
    (st,) = seen
    assert st["busy"] is None and st["phase"] == "" and st["last"]["commit"] == b and not st["last"]["ok"]
    assert st["last"]["state"] == {"install": "unknown", "verification": "unfinished", "after": "verify-failed"}[when]
    if when == "after":
        assert st["last"]["output"] == "503" and st["last"]["back"]["commit"] == a[:12] and len(st["last"]["back"]["step1"]) == 3


@pytest.mark.parametrize("when", ["install, no verify", "install", "verification, new commit", "verification, known commit"])
def test_a_moved_head_marks_nothing(proj, tmp_path, when):
    root, _ = proj
    path = tmp_path / "installs.json"
    log = InstallLog(path)
    before = _head(root)
    if when == "verification, known commit":
        log.mark(root, before, "verified")
    runner, check = Runner(), Verifier()
    if when.startswith("install"):
        run = lambda cmd, **kw: _next(root, 1) and runner(cmd, **kw)  # noqa: E731
    else:
        run, check.during = runner, lambda: _next(root, 1)
    _, last = _run(root, {} if "no verify" in when else VERIFY, runner=run, verifier=check, log=log)
    assert last["moved"] is True and last["commit"] == before
    assert (last["state"], last["ok"]) == (("unverified", True) if "no verify" in when else ("moved", False))
    assert len(check.calls) == (1 if when.startswith("verification") else 0)
    assert _marks(log, root) == ({before: "verified"} if when == "verification, known commit" else {})
    again = install.Installer(log=InstallLog(path)).status(root)["last"]
    assert again["moved"] is True and again["state"] == last["state"]


def test_a_verification_that_breaks_is_unfinished_not_failed(proj):
    root, _ = proj
    log = InstallLog()
    ins, last = _run(root, log=log, verifier=Verifier(exc=RuntimeError("x")))
    assert last["state"] == "unfinished" and not last["ok"] and "RuntimeError" in last["output"] and ins.busy(root) is None
    assert _marks(log, root) == {_head(root): "installed"}


def test_a_thread_that_does_not_start_is_a_failed_install(proj):
    root, _ = proj

    def no_thread(target, daemon=True):
        raise RuntimeError("can't start new thread")
    ins = install.Installer(run=Runner(), docker=lambda: "docker", spawn=no_thread)
    p = install.plan(root, {})
    with pytest.raises(ValueError, match="could not start the install"):
        ins.start(root, p, p["expect"])
    last = ins.status(root)["last"]
    assert last["state"] == "failed" and "new thread" in last["output"] and ins.busy(root) is None


def test_the_page_is_told_when_the_verification_starts_and_an_error_there_stops_nothing(proj):
    root, _ = proj
    told = []

    def on_phase(path):
        told.append(path)
        raise RuntimeError("page")
    _, last = _run(root, on_phase=on_phase)
    assert told == [str(root)] and last["state"] == "verified"


def test_docker_cannot_be_changed_while_verifying(proj):
    root, _ = proj
    stacks = dockerstack.Stacks(run=lambda cmd, **kw: R(1, "", ""), docker=lambda: "docker", spawn=inline)
    refused = []

    def click():
        with pytest.raises(ValueError, match="being installed"):
            stacks.start(root, "up")
        refused.append(True)
    ins = _installer(Runner(), verifier=Verifier(during=click))
    stacks.blocked = ins.busy
    p = install.plan(root, VERIFY)
    ins.start(root, p, p["expect"])
    assert refused == [True] and ins.status(root)["last"]["state"] == "verified"


# ---------------------------------------------------------------- verify again
def _again(root, ins, entry=VERIFY, err=""):
    return install.verify_plan(root, entry, err, ins.status(root)["last"])


def _failed(root, log=None, entry=VERIFY):
    """An installer whose last verification failed, and its verifier (which now succeeds)."""
    log = log or InstallLog()
    check = Verifier(ok=False, output="503")
    ins, _ = _run(root, entry, verifier=check, log=log)
    check.result = {**check.result, "ok": True, "output": ""}
    return ins, check, log


def test_verify_again_shows_the_command_and_the_commit(proj):
    root, _ = proj
    ins, _, _ = _failed(root)
    p = _again(root, ins)
    assert p["ok"] and p["command"] == "curl -fsS http://localhost:8000/health" and p["timeout"] == 120
    assert p["commit"] == _head(root)[:12] and p["subject"] == "chore: compose" and p["branch"] == "main" and p["unknown"] is False


def test_verify_again_keeps_the_original_start(proj):
    root, _ = proj
    ins, check, log = _failed(root)
    before, done = ins.status(root)["last"], []
    ins.on_done = done.append
    p = _again(root, ins)
    st = ins.verify(root, p, p["expect"])
    last = st["last"]
    assert len(check.calls) == 2 and last["state"] == "verified" and last["ok"] and last["back"] is None and last["output"] == ""
    assert last["started"] == before["started"] and last["at"] > before["at"] and done == [str(root)]
    assert _marks(log, root) == {_head(root): "verified"} and log.last(root) == last


def test_verify_again_after_an_unknown_result(proj, tmp_path):
    """The Chief was restarted during the install: nothing says the commit was installed until the verification passes."""
    root, _ = proj
    path = tmp_path / "installs.json"
    log = InstallLog(path)
    log.set_last(root, {"method": "compose", "state": "installing", "ok": False, "commit": _head(root), "branch": "main", "started": 5.0, "at": 5.0,
                        "steps": [], "output": "", "dirty": False, "moved": False, "once": False, "cut": 0, "back": None})
    seen = []
    ins = _installer(Runner(), log=log, verifier=Verifier(during=lambda: seen.append(install.Installer(log=InstallLog(path)).status(root)["last"]["state"])))
    p = _again(root, ins)
    assert p["ok"] and p["unknown"] is True
    ins.verify(root, p, p["expect"])
    assert seen == ["unknown"] and ins.status(root)["last"]["state"] == "verified" and ins.status(root)["last"]["started"] == 5.0


def test_verify_again_shows_the_current_install_command(proj):
    root, _ = proj
    log = InstallLog()
    _run(root, log=log)
    _next(root, 1)
    x, y = ({**VERIFY, "command": [c], "timeout": 60} for c in ("old-way", "new-way"))
    ins, check, _ = _failed(root, log, x)
    assert ins.status(root)["last"]["back"]["step1"][-1] == "old-way"
    check.result["ok"] = False
    p = _again(root, ins, y)
    ins.verify(root, p, p["expect"])
    last = ins.status(root)["last"]
    assert last["state"] == "verify-failed" and last["back"]["step1"][-1] == "new-way"


def test_verify_again_refusals(proj):
    root, _ = proj
    ins, check, _ = _failed(root)
    last = ins.status(root)["last"]

    def why(entry=VERIFY, err="", last=last):
        p = install.verify_plan(root, entry, err, last)
        assert not p["ok"] and p["problems"]
        assert all(translate(x, "pt") != x for x in p["problems"])
        with pytest.raises(ValueError):
            ins.verify(root, p, p["expect"])
        return " ".join(p["problems"])
    assert "is invalid" in why({}, "the install entry of this project in projects.json is invalid: x")
    assert "no verification command" in why({"command": ["x"], "timeout": 60})
    assert "no install" in why(last=None)
    for state, words in (("failed", "install failed"), ("verified", "already verified")):
        assert words in why(last={**last, "state": state})
    for state in ("moved", "unverified"):
        assert "changed during the install" in why(last={**last, "state": state, "moved": True})
    _g(root, "checkout", "-q", "--detach")
    assert "detached" in why()
    _g(root, "checkout", "-q", "main")
    good = _again(root, ins)
    for changed in ({**VERIFY, "command": ["other"], "timeout": 60}, {"verify": {**CHECK, "timeout": 60}}):
        with pytest.raises(ValueError, match="changed since the plan was shown"):
            ins.verify(root, _again(root, ins, changed), good["expect"])
    _next(root, 1)
    assert "not the one that was installed" in why()
    _g(root, "rm", "-q", "docker-compose.yml")
    assert "only updates the code" in why()
    assert len(check.calls) == 1 and ins.status(root)["last"] == last


def test_verify_again_waits_for_what_is_running(proj):
    root, _ = proj
    ins, _, _ = _failed(root)
    p = _again(root, ins)
    held = []
    ins._spawn = lambda target, daemon=True: type("T", (), {"start": lambda s: held.append(target)})()
    ins.verify(root, p, p["expect"])
    assert ins.status(root)["phase"] == "verifying"
    with pytest.raises(ValueError, match="already being installed"):
        ins.verify(root, p, p["expect"])
    held[0]()
    with pytest.raises(ValueError, match="changed since the plan was shown"):          # the result it was asked about is gone
        ins.verify(root, p, p["expect"])
    ins.other_busy = lambda path: "up"
    ins2, _, _ = _failed(root)
    ins2.other_busy = lambda path: "up"
    p = _again(root, ins2)
    with pytest.raises(ValueError, match="Docker services are being changed"):
        ins2.verify(root, p, p["expect"])
    assert ins2.busy(root) is None and ins2.status(root)["phase"] == ""


def test_verify_again_that_does_not_start_keeps_the_last_result(proj):
    root, _ = proj
    log = InstallLog()
    _run(root, log=log)
    _next(root, 1)
    ins, _, _ = _failed(root, log)
    before, done = ins.status(root)["last"], []
    assert before["back"]

    def no_thread(target, daemon=True):
        raise RuntimeError("no thread")
    ins._spawn, ins.on_done = no_thread, done.append
    p = _again(root, ins)
    with pytest.raises(ValueError, match="could not start the verification"):
        ins.verify(root, p, p["expect"])
    assert ins.status(root) == {"busy": None, "phase": "", "last": before} and log.last(root) == before and done == []


def test_a_head_that_moves_while_verifying_again_leaves_the_commit_as_it_was(proj):
    root, _ = proj
    ins, check, log = _failed(root)
    check.during = lambda: _next(root, 1)
    p = _again(root, ins)
    ins.verify(root, p, p["expect"])
    last = ins.status(root)["last"]
    assert last["state"] == "moved" and last["moved"] is True and _marks(log, root) == {}


# ---------------------------------------------------------------- the default verification
def _default(root, entry=None):
    return install.effective(root, entry or {}, "")


def test_effective(proj, tmp_path, monkeypatch):
    root, _ = proj
    plain = tmp_path / "plain"
    plain.mkdir()
    command = {"command": ["./deploy.sh"], "timeout": 60}
    assert _default(plain)["verification"] == "code"
    assert _default(root, dict(VERIFY))["verification"] == "own" and _default(root, dict(VERIFY))["verify"] == CHECK
    got = _default(root)
    assert got["verification"] == "default" and got["verify"] == install.DEFAULT_VERIFY and got["verify"] is not install.DEFAULT_VERIFY
    assert got["verify"]["default"] is True and got["verify"]["command"][1].endswith("composecheck.py")
    assert _default(root, command)["verification"] == "none" and "verify" not in _default(root, command)
    assert install.effective(root, {}, "broken")["verification"] == "" and "verify" not in install.effective(root, {}, "broken")
    assert command == {"command": ["./deploy.sh"], "timeout": 60}                       # the entry itself is not touched
    monkeypatch.setattr(install.home, "APP_ROOT", root)                                 # the Chief's own project
    assert _default(root)["verification"] == "self" and _default(root, command)["verification"] == "self"
    assert "verify" not in _default(root) and _default(root, dict(VERIFY))["verification"] == "own"


def test_the_default_is_part_of_the_confirmed_plan(proj):
    root, _ = proj
    p = install.plan(root, _default(root))
    assert p["verification"] == "default" and p["verify"] == {"command": "", "timeout": 120, "default": True}
    assert p["expect"]["verify"]["default"] is True
    ins = _installer(Runner())
    with pytest.raises(ValueError, match="changed since the plan"):
        ins.start(root, install.plan(root, _default(root, dict(VERIFY))), p["expect"])


def test_a_default_verification(proj):
    root, _ = proj
    log = InstallLog()
    lines = "«web» 1/1 running"
    check = Verifier(output=lines)
    _, last = _run(root, _default(root), verifier=check, log=log)
    assert check.calls == [(install.DEFAULT_VERIFY["command"], str(root), 120)]
    assert last["ok"] and last["state"] == "verified" and last["default"] is True and last["services"] == lines
    assert "Started" in last["output"] and last["unchecked"] is False and log.candidates(root, "")[0]["default"] is True
    a = _head(root)
    _next(root, 1)
    _, last = _run(root, _default(root), verifier=Verifier(ok=False, output="«web» 0/1 up; unhealthy"), log=log)
    assert last["state"] == "verify-failed" and last["default"] is True and last["services"] == ""
    assert last["back"]["commit"] == a[:12] and last["back"]["default"] is True


def test_an_own_verification_and_none_are_marked_as_such(proj):
    root, _ = proj
    _, last = _run(root, _default(root, dict(VERIFY)), verifier=Verifier(output="ok"))
    assert last["default"] is False and last["services"] == "" and last["unchecked"] is False
    _, last = _run(root, _default(root, {"command": ["./deploy.sh"], "timeout": 60}))
    assert last["state"] == "unverified" and last["unchecked"] is True and last["default"] is False


def test_verify_again_after_the_default(proj):
    root, _ = proj
    log = InstallLog()
    ins, _ = _run(root, _default(root), verifier=Verifier(), log=log)
    refused = _again(root, ins, _default(root))
    assert not refused["ok"] and any("already verified" in x for x in refused["problems"])
    pl = _again(root, ins, _default(root, dict(VERIFY)))
    assert pl["ok"], pl["problems"]
    ins.verify(root, pl, pl["expect"])
    last = ins.status(root)["last"]
    assert last["state"] == "verified" and last["default"] is False and last["services"] == ""


def test_an_old_unverified_compose_install_can_be_verified_by_default(proj):
    root, _ = proj
    ins, _ = _run(root, {})
    pl = _again(root, ins, _default(root))
    assert pl["ok"] and pl["command"] == "" and pl["default"] is True and pl["timeout"] == 120


def test_can_verify(proj):
    root, _ = proj
    ins, done = _run(root, _default(root))
    own, default = CHECK, install.DEFAULT_VERIFY
    for state in install.AGAIN:
        last = {**done, "state": state}
        assert install.can_verify(last, own, "compose") and install.can_verify(last, default, "compose")
    assert install.can_verify(done, own, "compose") and not install.can_verify(done, default, "compose")
    assert not install.can_verify({**done, "default": False}, own, "compose")
    failed = {**done, "state": "verify-failed"}
    assert not install.can_verify(failed, own, "") and not install.can_verify(None, own, "compose")
    assert not install.can_verify(failed, {}, "compose") and not install.can_verify({**failed, "moved": True}, own, "compose")
    assert not install.can_verify({**done, "state": "failed"}, own, "compose")


def test_a_failed_up_of_a_compose_that_cannot_be_read_hides_its_error(proj, tmp_path):
    root, _ = proj
    path = tmp_path / "installs.json"
    ins, last = _run(root, _default(root), runner=Runner(rc=1, out="invalid containerPort: s3cr3t-value", config_rc=1),
                     log=InstallLog(path))
    assert last["state"] == "failed" and last["output"] == dockerstack.UNREADABLE.format(1)
    assert "s3cr3t" not in str(ins.status(root)) and "s3cr3t" not in path.read_text(encoding="utf-8")
    _, last = _run(root, _default(root), runner=Runner(rc=1, out="no space left"))
    assert last["output"] == "no space left"
    command = Runner(rc=1, out="boom", config_rc=1)
    _, last = _run(root, {"command": ["./deploy.sh"], "timeout": 60}, runner=command)
    assert last["output"] == "boom" and len(command.calls) == 1


def test_verifying_again_forgets_that_there_was_no_way_to_check(proj):
    root, _ = proj
    command = {"command": ["./deploy.sh"], "timeout": 60}
    ins, last = _run(root, _default(root, command))
    assert last["unchecked"] is True
    pl = _again(root, ins, _default(root, {**command, **VERIFY}))
    ins.verify(root, pl, pl["expect"])
    assert ins.status(root)["last"]["state"] == "verified" and ins.status(root)["last"]["unchecked"] is False
