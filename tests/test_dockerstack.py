"""«Docker services» on a project page: the state of the project's compose stack, and «Start» / «Stop» run by the server."""
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import dockerstack  # noqa: E402


class R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class FakeDocker:
    """Answers `docker compose ...` like docker does; records every command."""

    def __init__(self, services=("db", "web"), running=(), daemon=True, action_rc=0, action_err="", elsewhere=()):
        self.services, self.running, self.daemon = list(services), set(running), daemon
        self.action_rc, self.action_err, self.calls = action_rc, action_err, []
        self.elsewhere = list(elsewhere)      # rows of `docker ps -a`: containers of this project started from another folder

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        assert cmd[0] == "docker" and kw.get("cwd") and kw.get("timeout")
        if cmd[1:] == ["compose", "config", "--quiet"]:
            return R(0)
        if not self.daemon and cmd[1:] != ["compose", "config", "--services"]:      # reading the file needs no daemon
            return R(1, "", "Cannot connect to the Docker daemon at unix:///var/run/docker.sock\n")
        if cmd[1] == "ps":                     # plain `docker ps -a`, for containers started from another folder
            return R(0, "\n".join(json.dumps(r) for r in self.elsewhere) + "\n")
        assert cmd[1] == "compose"
        sub = cmd[2:]
        if sub[:2] == ["config", "--no-interpolate"]:
            return R(0, json.dumps({"name": "demoapp", "services": {s: {} for s in self.services}}))
        if sub == ["config", "--services"]:
            return R(0, "\n".join(self.services) + "\n")
        if sub[:2] == ["ps", "-a"]:
            rows = [{"Service": s, "State": "running" if s in self.running else "exited",
                     "Status": "Up 2 minutes" if s in self.running else "Exited (0) 3 months ago"}
                    for s in self.services if s in self.running or s != "never-created"]
            return R(0, "\n".join(json.dumps(r) for r in rows) + "\n")
        if sub == ["up", "-d"]:
            self.running = set(self.services) if not self.action_rc else self.running
            return R(self.action_rc, "", self.action_err or " Container x-db-1  Started\n")
        if sub == ["stop"]:
            self.running = set()
            return R(0, "", " Container x-db-1  Stopped\n")
        raise AssertionError(f"unexpected command {cmd}")


def inline(target, daemon=True):
    """A Thread stand-in that runs at once, so the tests need no waiting."""
    class T:
        def start(self):
            target()
    return T()


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "demoapp"
    p.mkdir()
    (p / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    return p


def stacks(fake, **kw):
    return dockerstack.Stacks(run=fake, docker=lambda: "docker", spawn=lambda target, daemon=True: inline(target), **kw)


def test_a_project_without_a_compose_file_has_no_docker_block(tmp_path):
    assert stacks(FakeDocker()).status(str(tmp_path)) is None


@pytest.mark.parametrize("name", ["compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"])
def test_every_standard_compose_file_name_is_found(tmp_path, name):
    (tmp_path / name).write_text("services: {}\n", encoding="utf-8")
    assert dockerstack.compose_file(str(tmp_path)) == name


def test_status_counts_running_services_out_of_all(proj):
    st = stacks(FakeDocker(services=["db", "web", "cache"], running=["db"])).status(str(proj))
    assert st["available"] is True and st["file"] == "docker-compose.yml"
    assert (st["running"], st["total"]) == (1, 3)
    assert [(s["name"], s["state"]) for s in st["services"]] == [("cache", "exited"), ("db", "running"), ("web", "exited")]
    assert st["busy"] is None and st["last"] is None


def test_a_service_that_was_never_created_counts_as_stopped(proj):
    st = stacks(FakeDocker(services=["db", "never-created"], running=["db"])).status(str(proj))
    assert (st["running"], st["total"]) == (1, 2)
    assert {"name": "never-created", "state": "not created", "status": ""} in st["services"]


def test_docker_compose_ps_as_a_json_array_is_read_too(proj):
    def run(cmd, **kw):
        if cmd[2:] == ["config", "--services"]:
            return R(0, "db\n")
        return R(0, json.dumps([{"Service": "db", "State": "running", "Status": "Up"}]))
    assert stacks(run).status(str(proj))["running"] == 1


def test_no_docker_or_a_stopped_daemon_is_reported_not_raised(proj):
    st = dockerstack.Stacks(run=FakeDocker(), docker=lambda: None).status(str(proj))
    assert st["available"] is False and "not installed" in st["error"]
    st = stacks(FakeDocker(daemon=False)).status(str(proj))
    assert st["available"] is False and "Docker" in st["error"]


def test_status_is_cached_for_a_few_seconds(proj):
    fake, now = FakeDocker(), [100.0]
    s = stacks(fake, clock=lambda: now[0])
    s.status(str(proj))
    n = len(fake.calls)
    s.status(str(proj))
    assert len(fake.calls) == n                        # from the cache
    now[0] += dockerstack.CACHE_S + 1
    s.status(str(proj))
    assert len(fake.calls) > n


def test_start_runs_compose_up_detached_in_the_project_folder(proj):
    fake = FakeDocker(services=["db", "web"])
    s = stacks(fake)
    s.start(str(proj), "up")
    cmd, kw = next((c, k) for c, k in fake.calls if c[2:] == ["up", "-d"])
    assert Path(kw["cwd"]) == proj and kw["timeout"] == dockerstack.TIMEOUTS["up"]
    st = s.status(str(proj))
    assert (st["running"], st["total"]) == (2, 2) and st["busy"] is None
    assert st["last"]["action"] == "up" and st["last"]["ok"] is True and "Started" in st["last"]["output"]


def test_stop_never_removes_containers_or_volumes(proj):
    fake = FakeDocker(running=["db", "web"])
    s = stacks(fake)
    s.start(str(proj), "stop")
    actions = [c[2:] for c, _ in fake.calls if c[1] == "compose" and c[2] not in ("config", "ps")]
    assert actions == [["stop"]]
    assert s.status(str(proj))["running"] == 0


@pytest.mark.parametrize("bad", ["down", "rm", "up -d", "", None, "restart", ["up"]])
def test_only_up_and_stop_are_accepted(proj, bad):
    fake = FakeDocker()
    with pytest.raises(ValueError):
        stacks(fake).start(str(proj), bad)
    assert not fake.calls


def test_start_refuses_a_folder_without_compose_and_a_missing_docker(tmp_path, proj):
    with pytest.raises(ValueError, match="Compose file"):
        stacks(FakeDocker()).start(str(tmp_path), "up")
    with pytest.raises(ValueError, match="not installed"):
        dockerstack.Stacks(run=FakeDocker(), docker=lambda: None).start(str(proj), "up")


def test_one_action_at_a_time_per_project(proj):
    gate, fake = threading.Event(), FakeDocker()

    def slow(cmd, **kw):
        if cmd[2:] == ["up", "-d"]:
            gate.wait(5)
        return fake(cmd, **kw)

    s = dockerstack.Stacks(run=slow, docker=lambda: "docker")         # a real thread this time
    s.start(str(proj), "up")
    assert s.status(str(proj))["busy"] == "up"
    with pytest.raises(ValueError, match="already"):
        s.start(str(proj), "stop")
    gate.set()
    s.wait(str(proj), 5)
    assert s.status(str(proj))["busy"] is None


def test_a_failed_action_keeps_the_error_without_secrets(proj):
    fake = FakeDocker(action_rc=1, action_err="Error: password=hunter2 rejected by 10.0.0.12\nno space left on device\n")
    s = stacks(fake)
    s.start(str(proj), "up")
    last = s.status(str(proj))["last"]
    assert last["ok"] is False and "no space left on device" in last["output"]
    assert "hunter2" not in last["output"] and "10.0.0.12" not in last["output"]


def test_a_timeout_or_crash_of_docker_is_a_failed_action_not_a_dead_thread(proj):
    import subprocess

    def run(cmd, **kw):
        if cmd[2:] == ["up", "-d"]:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return FakeDocker()(cmd, **kw)

    s = stacks(run)
    s.start(str(proj), "up")
    last = s.status(str(proj))["last"]
    assert last["ok"] is False and "too long" in last["output"] and s.status(str(proj))["busy"] is None


def test_a_hung_docker_is_asked_once_while_other_polls_get_the_last_known_state(proj):
    gate, calls, fake = threading.Event(), [], FakeDocker(running=["db"])

    def hung(cmd, **kw):
        calls.append(cmd)
        if len(calls) > 4:                               # the first read (4 docker calls) answers; the next one hangs
            gate.wait(5)
        return fake(cmd, **kw)

    now = [0.0]
    s = dockerstack.Stacks(run=hung, docker=lambda: "docker", clock=lambda: now[0])
    assert s.status(str(proj))["running"] == 1
    now[0] += dockerstack.CACHE_S + 1
    t = threading.Thread(target=s.status, args=(str(proj),))
    t.start()
    for _ in range(100):
        if len(calls) > 4:
            break
        threading.Event().wait(0.01)
    n = len(calls)
    for _ in range(5):                                   # more polls while docker hangs: no new docker processes
        assert s.status(str(proj))["running"] == 1
    assert len(calls) == n
    gate.set()
    t.join(5)


def test_a_read_that_started_before_an_action_ended_does_not_overwrite_the_new_state(proj):
    fake = FakeDocker(services=["db"])
    started, release = threading.Event(), threading.Event()

    def run(cmd, **kw):
        if cmd[2:3] == ["ps"] and not release.is_set():
            started.set()
            release.wait(5)                               # an old read, stuck until the action is over
            return R(0, json.dumps({"Service": "db", "State": "exited", "Status": "Exited"}) + "\n")
        return fake(cmd, **kw)

    s = stacks(run)
    old = threading.Thread(target=s.status, args=(str(proj),))
    old.start()
    started.wait(5)
    s.start(str(proj), "up")                              # runs inline: db is now running
    release.set()
    old.join(5)
    assert s.status(str(proj))["running"] == 1


def test_an_unexpected_error_never_leaves_the_project_busy(proj, monkeypatch):
    monkeypatch.setattr(dockerstack, "_tail", lambda text: 1 / 0)
    s = stacks(FakeDocker())
    s.start(str(proj), "up")
    st = s.status(str(proj))
    assert st["busy"] is None and st["last"]["ok"] is False
    s.start(str(proj), "stop")                            # not refused as «already being changed»


def test_a_thread_that_cannot_start_releases_the_project(proj):
    def broken(target, daemon=True):
        class T:
            def start(self):
                raise RuntimeError("can't start new thread")
        return T()

    s = dockerstack.Stacks(run=FakeDocker(), docker=lambda: "docker", spawn=broken)
    with pytest.raises(ValueError, match="could not start"):
        s.start(str(proj), "up")
    assert s.status(str(proj))["busy"] is None


def test_the_output_kept_is_short(proj):
    fake = FakeDocker(action_err="".join(f"line {i}\n" for i in range(500)))
    s = stacks(fake)
    s.start(str(proj), "up")
    out = s.status(str(proj))["last"]["output"]
    assert len(out) <= dockerstack.MAX_OUTPUT and "line 499" in out


# ---- containers this compose file would collide with, started from another folder («Install on this server» checks it)
def _labels(project, folder):
    return (f"com.docker.compose.config-hash=abc,com.docker.compose.project.config_files={folder}/docker-compose.yml,"
            f"com.docker.compose.project.working_dir={folder},com.docker.compose.project={project},com.docker.compose.service=web")


def _fake(config, rows, config_rc=0):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[1:3] == ["compose", "config"]:
            assert "--no-interpolate" in cmd            # a missing .env variable must not hide the check
            return R(config_rc, json.dumps(config), "error")
        if cmd[1:3] == ["ps", "-a"]:
            return R(0, "\n".join(json.dumps(r) for r in rows) + "\n")
        raise AssertionError(cmd)
    return run, calls


def test_a_fixed_container_name_started_from_another_folder_is_found(proj):
    config = {"name": "demoapp", "services": {"tracker": {"container_name": "tracker-app"}}}
    rows = [{"Names": "tracker-app", "State": "running", "Labels": _labels("tracker-app", "/home/u/docker/tracker-app")},
            {"Names": "other-db-1", "State": "running", "Labels": _labels("other", "/x")}]
    run, _ = _fake(config, rows)
    assert dockerstack.foreign_containers(proj, run=run, docker=lambda: "docker") == [
        {"name": "tracker-app", "folder": "/home/u/docker/tracker-app", "state": "running"}]


def test_the_same_compose_project_from_another_folder_is_found(proj):
    rows = [{"Names": "demoapp-web-1", "State": "exited", "Labels": _labels("demoapp", "/elsewhere/demoapp")}]
    run, _ = _fake({"name": "demoapp", "services": {"web": {}}}, rows)
    assert [c["name"] for c in dockerstack.foreign_containers(proj, run=run, docker=lambda: "docker")] == ["demoapp-web-1"]


def test_containers_of_this_folder_and_unrelated_ones_are_not_a_conflict(proj):
    rows = [{"Names": "demoapp-web-1", "State": "running", "Labels": _labels("demoapp", str(proj))},
            {"Names": "paperless", "State": "running", "Labels": ""}]
    run, _ = _fake({"name": "demoapp", "services": {"web": {}}}, rows)
    assert dockerstack.foreign_containers(proj, run=run, docker=lambda: "docker") == []


def test_a_container_with_the_name_not_made_by_compose_is_a_conflict(proj):
    rows = [{"Names": "fixed", "State": "running", "Labels": ""}]
    run, _ = _fake({"name": "demoapp", "services": {"web": {"container_name": "fixed"}}}, rows)
    assert dockerstack.foreign_containers(proj, run=run, docker=lambda: "docker") == [{"name": "fixed", "folder": "", "state": "running"}]


def test_when_docker_cannot_tell_there_is_no_conflict_reported(proj):
    run, _ = _fake({}, [], config_rc=1)
    assert dockerstack.foreign_containers(proj, run=run, docker=lambda: "docker") == []
    assert dockerstack.foreign_containers(proj, run=run, docker=lambda: None) == []


# ---- a project whose services run from another folder (a copy deployed by hand): shown, never started or stopped here
ELSEWHERE = [{"Names": "demoapp-web-1", "State": "running", "Status": "Up 2 days",
              "Labels": "com.docker.compose.project.working_dir=/home/u/docker/demoapp,com.docker.compose.project=demoapp"}]


def test_services_running_from_another_folder_are_shown_with_that_folder(proj):
    st = stacks(FakeDocker(elsewhere=ELSEWHERE)).status(str(proj))
    assert st["elsewhere"] == [{"name": "demoapp-web-1", "folder": "/home/u/docker/demoapp", "state": "running"}]


def test_even_when_this_folder_cannot_be_read_the_other_folder_explains_it(proj):
    fake = FakeDocker(elsewhere=ELSEWHERE)

    def run(cmd, **kw):                      # this folder has no .env: compose fails here, like a project on the server
        if cmd[1] == "compose" and (cmd[2:] == ["config", "--services"] or cmd[2:4] == ["ps", "-a"]):
            return R(1, "", "required variable TAILSCALE_IP is missing a value\n")
        return fake(cmd, **kw)
    st = stacks(run).status(str(proj))
    assert st["elsewhere"] and st["elsewhere"][0]["folder"] == "/home/u/docker/demoapp"


def test_start_and_stop_are_refused_when_the_services_run_from_another_folder(proj):
    fake = FakeDocker(elsewhere=ELSEWHERE)
    for action in ("up", "stop"):
        with pytest.raises(ValueError, match="another folder"):
            stacks(fake).start(str(proj), action)
    assert not [c for c, _ in fake.calls if c[2:3] in (["up"], ["stop"])]


def test_no_other_folder_means_no_elsewhere(proj):
    assert stacks(FakeDocker()).status(str(proj))["elsewhere"] == []


def test_a_compose_that_cannot_be_read_never_shows_its_error(proj):
    def run(cmd, **kw):
        if cmd[1] == "ps" or cmd[2:4] == ["config", "--no-interpolate"]:
            return R(1)
        return R(1, "", "invalid containerPort: s3cr3t-value")
    s = stacks(run)
    st = s.start(str(proj), "up")
    assert st["error"] == dockerstack.UNREADABLE.format(1) == st["last"]["output"] and "s3cr3t" not in str(st)


@pytest.mark.parametrize("result, expected", [
    (R(0), ""), (R(15), dockerstack.UNREADABLE.format(15)),
    (dockerstack.subprocess.TimeoutExpired("docker", 20), "Docker did not answer in time"),
    (OSError("s3cr3t-value"), "could not run docker: OSError"),
])
def test_unreadable(tmp_path, result, expected):
    def run(cmd, **kw):
        assert cmd == ["docker", "compose", "config", "--quiet"] and kw["stdout"] == dockerstack.subprocess.DEVNULL
        assert kw["timeout"] == dockerstack.STATUS_TIMEOUT
        if isinstance(result, Exception):
            raise result
        return result
    assert dockerstack.unreadable(tmp_path, run, "docker") == expected
