"""The default verification of a compose install: every service of the compose file stays up (`scripts/composecheck.py`)."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import composecheck  # noqa: E402
import dockerstack  # noqa: E402
from i18n import translate  # noqa: E402


def row(service, cid=None, state="running", health="", code=0, oneoff=False):
    return {"Service": service, "ID": cid or service + "-1", "State": state, "Health": health, "ExitCode": code,
            "Labels": "com.docker.compose.project=p,com.docker.compose.oneoff=" + ("True" if oneoff else "False")}


def conf(**services):
    return {"name": "p", "services": services}


def needs(dep):
    return {"depends_on": {dep: {"condition": "service_completed_successfully"}}}


# (config, ps rows, seconds up by container id, passes, a line that must be there)
CASES = {
    "1 all up, one for days": (conf(db={}, web={}), [row("db"), row("web")], {"db-1": 30, "web-1": 500000}, True, "«web» 1/1 running"),
    "2 dies": (conf(web={}), [row("web", state="exited", code=3)], {}, False, "«web» 0/1 up; exited with code 3"),
    "3 restart loop": (conf(web={}), [row("web", state="restarting", code=1)], {}, False, "«web» 0/1 up; state restarting"),
    "3b running between restarts": (conf(web={}), [row("web")], {"web-1": 2}, False, "«web» 0/1 up; running for less than 15 s"),
    "4 unhealthy": (conf(web={}), [row("web", health="unhealthy")], {"web-1": 60}, False, "«web» 0/1 up; unhealthy"),
    "5 healthy": (conf(web={}), [row("web", health="healthy")], {"web-1": 60}, True, "«web» 1/1 running, healthy"),
    "6 healthy but new": (conf(web={}), [row("web", health="healthy")], {"web-1": 14}, False,
                          "«web» 0/1 up; running for less than 15 s"),
    "7 one of two down": (conf(web={"deploy": {"replicas": 2}}), [row("web"), row("web", "web-2", "exited", code=1)], {"web-1": 60},
                          False, "«web» 1/2 up; exited with code 1"),
    "8 no container": (conf(web={}), [], {}, False, "«web» 0/1 up; a container is missing"),
    "8b fewer than scale": (conf(web={"scale": 2}), [row("web")], {"web-1": 60}, False, "«web» 1/2 up; a container is missing"),
    "9 replicas 0": (conf(web={}, off={"deploy": {"replicas": 0}}), [row("web")], {"web-1": 60}, True, "«web» 1/1 running"),
    "9b scale 0": (conf(web={}, off={"scale": 0}), [row("web")], {"web-1": 60}, True, "«web» 1/1 running"),
    "10 orphans and runs": (conf(web={}), [row("web"), row("gone", state="exited", code=1), row("web", "run", "exited", code=1, oneoff=True)],
                            {"web-1": 60}, True, "«web» 1/1 running"),
    "11 task expected": (conf(mig={}, web=needs("mig")), [row("mig", state="exited"), row("web")], {"web-1": 60}, True,
                         "«mig» finished with exit code 0, as another service expects"),
    "12 task not declared": (conf(mig={}), [row("mig", state="exited")], {}, False,
                             "if a service is meant to finish, make the one that needs it depend on it with "
                             "«service_completed_successfully», or write a «verify» in projects.json"),
    "15 provider": (conf(ai={"provider": {"type": "x"}}, web={}), [row("web")], {"web-1": 60}, True,
                    "«ai» not verified: it is run by a provider and has no container"),
    "16 still starting": (conf(web={}), [row("web", health="starting")], {"web-1": 60}, False,
                          "if a service needs longer to start, write a «verify» with a larger «timeout» (up to 900 s) in projects.json"),
    "all replicas 0": (conf(off={"scale": 0}), [], {}, False, "there is no service to verify"),
    "only a provider": (conf(ai={"provider": {"type": "x"}}), [], {}, False, "there is no service to verify"),
}


@pytest.mark.parametrize("case", list(CASES))
def test_the_cases(case):
    config, rows, up, passes, line = CASES[case]
    ok, lines = composecheck.judge(config, rows, up)
    assert ok is passes and line in lines, lines
    assert not any("«off»" in x or "«gone»" in x for x in lines)


@pytest.mark.parametrize("name", ["auth", "auth-token", "password"])
def test_a_service_named_like_a_secret_keeps_its_numbers(name):
    for r, up in ((row(name), {name + "-1": 60}), (row(name, state="exited", code=2), {})):
        text = "\n".join(composecheck.judge(conf(**{name: {}}), [r], up)[1])
        assert dockerstack._tail(text) == text


def test_the_failure_survives_the_cut():
    services = {f"service-number-{i:02}": {} for i in range(39)} | {"broken": {}}
    rows = [row(n) for n in services if n != "broken"] + [row("broken", state="exited")]
    ok, lines = composecheck.judge(conf(**services), rows, {n + "-1": 60 for n in services})
    text = dockerstack._tail("\n".join(lines))
    assert not ok and "«broken» 0/1 up; exited with code 0" in text and "service_completed_successfully" in text


def test_names():
    text = ("…e» 1/1 running\n«ai» not verified: it is run by a provider and has no container\n«db» 1/1 running, healthy\n"
            "«mig» finished with exit code 0, as another service expects\n«web» 0/1 up; unhealthy")
    assert composecheck.names(text) == ["db", "mig"]


def every_line():
    out = []
    for config, rows, up, _, _ in CASES.values():
        out += composecheck.judge(config, rows, up)[1]
    out += [composecheck.UNREADABLE.format(15), composecheck.NO_ANSWER, composecheck.NO_LIST.format(1),
            "Docker is not installed on this machine", "Docker gave an answer the Chief cannot read"]
    return out


def test_every_line_is_translated():
    for line in every_line():
        pt = translate(line, "pt")
        assert pt != line, line
        for kept in line.split("«")[1:]:
            assert "«" + kept.split("»")[0] + "»" in pt, line


# ---- reading Docker

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)


class R:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class Docker:
    """Answers the four read-only commands the check runs."""

    def __init__(self, config=None, rows=(), ages=None, now=NOW, fail=None, hang=None, junk=None, offset="Z"):
        self.config, self.rows = config if config is not None else conf(web={}), list(rows)
        self.ages, self.now, self.offset = ages or {}, now, offset
        self.fail, self.hang, self.junk, self.calls = fail, hang, junk, []

    def _text(self, moment):
        if self.offset == "Z":
            return moment.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        return moment.astimezone(timezone(timedelta(hours=1))).strftime("%Y-%m-%dT%H:%M:%S.123456789+01:00")

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        assert kw["timeout"] > 0 and kw["stdin"] == subprocess.DEVNULL and kw["cwd"]
        what = cmd[2] if cmd[1] == "compose" else cmd[1]
        if what == self.hang:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        if what == self.fail:
            return R(1, "", "invalid containerPort: s3cr3t-value")
        if what == self.junk:
            return R(0, "not json {")
        if what == "config":
            return R(0, json.dumps(self.config), "s3cr3t-value")
        if what == "info":
            return R(0, self._text(self.now) + "\n")
        if what == "ps":
            return R(0, "\n".join(json.dumps(r) for r in self.rows) + "\n")
        assert what == "inspect"
        ids = cmd[4:]
        return R(0, "".join(f"{i} {self._text(self.now - timedelta(seconds=self.ages[i]))}\n" for i in ids if i in self.ages))


def check(fake, path=".", **kw):
    return composecheck.check(path, run=fake, docker=lambda: "docker", **kw)


def test_a_check_that_passes_runs_only_read_only_commands(tmp_path):
    fake = Docker(rows=[row("web")], ages={"web-1": 60})
    assert check(fake, tmp_path) == (True, ["«web» 1/1 running"])
    assert [c[0][1:3] for c in fake.calls] == [["compose", "config"], ["info", "--format"], ["compose", "ps"], ["inspect", "--format"]]
    assert all(c[1]["cwd"] == str(tmp_path) for c in fake.calls)


@pytest.mark.parametrize("kw, line", [
    ({"hang": "config"}, composecheck.NO_ANSWER), ({"hang": "ps"}, composecheck.NO_ANSWER),
    ({"fail": "config"}, composecheck.UNREADABLE.format(1)), ({"fail": "ps"}, composecheck.NO_LIST.format(1)),
    ({"fail": "inspect"}, "«web» 0/1 up; running for less than 15 s"), ({"fail": "info"}, composecheck.NO_LIST.format(1)),
    ({"junk": "config"}, "Docker gave an answer the Chief cannot read"), ({"junk": "ps"}, "Docker gave an answer the Chief cannot read"),
    ({"junk": "info"}, "Docker gave an answer the Chief cannot read"),
])
def test_docker_that_does_not_answer(kw, line):
    ok, lines = check(Docker(rows=[row("web")], ages={"web-1": 60}, **kw))
    assert ok is False and line in lines and "s3cr3t" not in str(lines), lines


def test_no_docker_and_a_container_that_vanished():
    assert composecheck.check(".", docker=lambda: None) == (False, ["Docker is not installed on this machine"])
    ok, lines = check(Docker(rows=[row("web")], ages={}))       # gone between `ps` and `inspect`
    assert not ok and "«web» 0/1 up; running for less than 15 s" in lines


def test_no_secret_leaves_the_script():
    config = conf(web={"environment": {"TOKEN": "s3cr3t-value"}})
    for fake in (Docker(config, [row("web", state="exited", code=1)]), Docker(config, fail="config"), Docker(config, fail="ps")):
        ok, lines = check(fake)
        assert not ok and "s3cr3t" not in str(lines)


@pytest.mark.parametrize("offset", ["Z", "+01:00"])
def test_the_clock_is_dockers(offset):
    ahead = datetime.now(timezone.utc) + timedelta(hours=1)
    assert check(Docker(rows=[row("web")], ages={"web-1": 20}, now=ahead, offset=offset))[0] is True
    assert check(Docker(rows=[row("web")], ages={"web-1": 10}, now=ahead, offset=offset))[0] is False


def test_all_calls_of_one_attempt_share_the_time():
    moment = [0.0]
    fake = Docker(rows=[row("web")], ages={"web-1": 60})

    def slow(cmd, **kw):
        moment[0] += 3
        return fake(cmd, **kw)
    ok, lines = composecheck.check(".", run=slow, docker=lambda: "docker", clock=lambda: moment[0])
    assert not ok and lines == [composecheck.NO_ANSWER]
    assert [c[1]["timeout"] for c in fake.calls] == [8, 5, 2]


@pytest.mark.skipif(os.name == "nt", reason="an empty PATH does not hide Docker Desktop on Windows")
def test_the_script_runs_by_itself(tmp_path):
    r = subprocess.run([sys.executable, str(SCRIPTS / "composecheck.py")], cwd=tmp_path, env={"PATH": ""}, capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 1 and r.stdout.strip() == "Docker is not installed on this machine"
