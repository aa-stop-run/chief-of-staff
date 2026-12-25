"""Install, verify and integrate through the server (app/server.py, in process), with real repositories and the install step faked."""
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "app", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import atomicio  # noqa: E402
import chief  # noqa: E402
import dockerstack  # noqa: E402
import install  # noqa: E402
import projectpage  # noqa: E402
import projectview  # noqa: E402
from features import FeatureError, Features  # noqa: E402
from installlog import InstallLog  # noqa: E402
from test_install import CHECK, Runner, Verifier, inline  # noqa: E402
from test_integrate import _commit, _g, remote, repo  # noqa: E402,F401
from test_landing_server import done  # noqa: E402

VERIFY = {"command": ["./up.sh"], "timeout": 60, "verify": CHECK}


class World:
    def __init__(self, s, root, state):
        self.s, self.root, self.state = s, root, state
        self.runner, self.check = Runner(), Verifier()

    def config(self, entry):
        (self.state / "projects.json").write_text(json.dumps({"install": {"Alfa": entry}}), encoding="utf-8")

    def post(self, what="install", lang="en", **body):
        me = types.SimpleNamespace(_lang=lang)
        return self.s.Handler._route_settings_projects(me, ["api", "project", what], {"name": "Alfa", **body})

    def run(self, what="install", **kw):
        """Both clicks; the last result."""
        plan = self.post(what)["plan"]
        self.post(what, confirm=True, expect=plan["expect"], **kw)
        return self.block()["last"]

    def block(self, lang="en"):
        return self.s.install_block(self.project(), lang)

    def project(self):
        return {"name": "Alfa", "path": str(self.root)}

    def head(self):
        return _g(self.root, "rev-parse", "HEAD")

    def requests(self, *rows):
        self.s.FEATURES._save([done(fid, "integrated", landing="install", landed_at=at, path=str(self.root)) for fid, at in rows])

    def card(self, fid):
        cards, _ = self.s._shown(self.s.FEATURES.list(), {"Alfa"}, "ws-now")
        return next((c for c in cards if c["id"] == fid), None)

    def extras(self, fid):
        """What the card shows beyond the request itself, built as the server builds it (in English)."""
        return self.s._card_extras(self.card(fid), {})

    def event(self, fid):
        return self.s.FEATURES._get(self.s.FEATURES._load(), fid)["history"][-1]["event"]


@pytest.fixture
def w(repo, tmp_path, monkeypatch):  # noqa: F811
    import server as s
    root, _ = repo
    state = tmp_path / "chief"
    state.mkdir()
    world = World(s, root, state)
    monkeypatch.setattr(s, "DEMO", False)
    monkeypatch.setattr(s, "CARD_FACTS", projectpage.TtlCache(ttl_s=30))
    monkeypatch.setattr(chief, "HOME", state)
    monkeypatch.setattr(chief, "load_projects", lambda: [world.project()])
    monkeypatch.setattr(s, "INSTALL_LOG", InstallLog(state / "installs.json"))
    monkeypatch.setattr(s, "FEATURES", Features(state, None, None, integrator=s._integrate, installable=s._installable))
    monkeypatch.setattr(s, "INSTALLS", install.Installer(run=lambda *a, **k: world.runner(*a, **k), docker=lambda: "docker", spawn=inline,
                                                         on_done=s._install_done, log=s.INSTALL_LOG, verifier=lambda *a: world.check(*a)))
    return world


def test_a_command_without_verify_keeps_the_cards(w):
    w.config({"command": ["./up.sh"]})
    w.requests(("a-1", 1.0), ("a-2", 1.0), ("a-3", 1.0))
    last = w.run()
    assert last["state"] == "unverified" and last["unchecked"] is True
    assert [w.card(i)["land_state"] for i in ("a-1", "a-2", "a-3")] == ["unverified"] * 3
    w.s.Handler._feature_action("a-1", "land-skip", {"step": "install"})
    assert w.event("a-1") == "finished without verification" and w.card("a-1") is None
    w.config({"command": ["./up.sh"], "verify": CHECK})
    plan = w.post("verify")["plan"]
    assert plan["ok"], plan["problems"]
    w.post("verify", confirm=True, expect=plan["expect"])
    assert [w.card(i) for i in ("a-2", "a-3")] == [None, None] and w.event("a-3") == "installed, verified"
    w.requests(("b-1", 1.0), ("b-2", 1.0), ("b-3", 1.0))             # a later install that verifies closes them all
    w.run()
    assert [w.card(i) for i in ("b-1", "b-2", "b-3")] == [None, None, None]


def test_a_verified_install_closes_the_card_and_says_so(w):
    w.config(VERIFY)
    w.requests(("a-1", 1.0))
    assert w.run()["state"] == "verified"
    assert w.event("a-1") == "installed, verified" and w.card("a-1") is None


def test_a_failed_verification_keeps_the_card_and_says_why(w):
    w.config(VERIFY)
    w.run()
    good = w.head()
    _commit(w.root, "b.py", "y = 1\n", "feat: b")
    w.check.result.update(ok=False, output="connection refused")
    w.requests(("a-1", 1.0), ("late", 9e12))
    last = w.run()
    assert last["state"] == "verify-failed" and last["output"] == "connection refused" and last["back"]["commit"] == good[:12]
    assert w.card("a-1")["land_state"] == "verify-failed" and w.card("a-1")["landing"] == "install"
    assert "land_state" not in w.card("late")                          # its work is not in what was installed
    view = projectview.requests_view("Alfa", w.s._feats_with_cost({}))
    assert {r["id"]: r["land_state"] for r in view["open"]} == {"a-1": "verify-failed", "late": ""}


@pytest.mark.parametrize("state,event", [("verify-failed", "finished with the verification failed"),
                                         ("unfinished", "finished without completing the verification")])
def test_finish_anyway_says_how_the_verification_was(w, state, event):
    w.config(VERIFY)
    w.check.result["ok"] = False
    w.check.exc = RuntimeError("x") if state == "unfinished" else None
    w.requests(("a-1", 1.0))
    assert w.run()["state"] == state and w.card("a-1")["land_state"] == state
    w.s.Handler._feature_action("a-1", "land-skip", {"step": "install", "outcome": "made up"})
    assert w.event("a-1") == event and w.card("a-1") is None


def test_the_block_shows_the_verification_and_the_command_as_it_is(w):
    w.config({"command": ["bash", "-c", "a && b"], "verify": CHECK})
    b = w.block()
    assert b["command"] == "bash -c 'a && b'" and b["verify"] == "curl -fsS http://localhost:8000/health" and b["verify_timeout"] == 120
    assert b["phase"] == "" and b["history"] == "" and b["can_verify"] is False and b["last"] is None
    phases = []
    w.check.during = lambda: phases.append(w.block()["phase"])
    w.run()
    assert phases == ["verifying"]


def test_no_route_runs_the_way_back(w):
    w.config(VERIFY)
    w.run()
    _commit(w.root, "b.py", "y = 1\n", "feat: b")
    w.check.result["ok"] = False
    back = w.run()["back"]
    head = w.head()
    w.runner.calls.clear()
    plan = w.post()["plan"]
    w.post(confirm=True, expect=plan["expect"], command=["rm"], commit=back["commit"], back=back, step1=back["step1"])
    assert [c for c, _ in w.runner.calls] == [["./up.sh"]] and w.head() == head and _g(w.root, "branch", "--show-current") == "main"


def _request(w):
    """A finished request whose branch is the one the `repo` fixture made."""
    f = w.s.FEATURES._load()
    w.s.FEATURES._save([*f, done("login-1", path=str(w.root))])
    return "login-1"


@pytest.mark.parametrize("pushed", [True, False])
def test_the_head_before_the_first_merge_is_kept(w, remote, monkeypatch, pushed):  # noqa: F811
    w.config(VERIFY)
    before, fid = w.head(), _request(w)
    fs = w.s.FEATURES
    # `repo` keeps the worktree where Features expects it only under its own folder: only the merge and the push matter here
    if not pushed:
        hook = remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        with pytest.raises(FeatureError, match="push"):
            fs.integrate(fid, fs.integrate_plan(fid)["expect"])
        assert w.s.INSTALL_LOG.candidates(w.root, "")[0]["commit"] == before
        hook.unlink()
    fs.integrate(fid, fs.integrate_plan(fid)["expect"])
    assert w.head() != before
    w.check.result["ok"] = False
    back = w.run()["back"]
    assert back["commit"] == before[:12] and back["state"] == "before"


def test_the_plan_of_an_integration_and_a_failed_one_record_nothing(w):
    fid, fs = _request(w), w.s.FEATURES
    fs.integrate_plan(fid)
    with pytest.raises(FeatureError):
        fs.integrate(fid, {"head": "something else"})
    assert w.s.INSTALL_LOG.candidates(w.root, "") == [] and not (w.state / "installs.json").exists()


@pytest.mark.parametrize("how", ["corrupt", "read-only"])
def test_a_broken_log_stops_nothing(w, monkeypatch, how):
    w.config(VERIFY)
    fid, fs = _request(w), w.s.FEATURES
    if how == "corrupt":
        (w.state / "installs.json").write_text("{", encoding="utf-8")
    else:
        real = atomicio.write_text

        def write(path, *a, **k):
            if Path(path).name == "installs.json":
                raise OSError("read-only")
            return real(path, *a, **k)
        monkeypatch.setattr(atomicio, "write_text", write)
    fs.integrate(fid, fs.integrate_plan(fid)["expect"])
    assert w.card(fid)["landing"] == "install"
    assert w.run()["state"] == "verified" and w.card(fid) is None
    assert w.block()["history"] == ("unreadable" if how == "corrupt" else "unwritable")


# ---- «Verify again»
def test_verify_again_takes_a_plan_and_a_confirmation(w):
    w.config(VERIFY)
    w.check.result.update(ok=False, output="503")
    w.requests(("a-1", 1.0))
    first = w.run()
    assert w.block()["can_verify"] is True
    w.requests(("a-1", 1.0), ("late", first["at"] + 60))
    w.check.result.update(ok=True, output="")
    calls = len(w.runner.calls)
    plan = w.post("verify")["plan"]
    assert plan["ok"] and plan["commit"] == w.head()[:12] and len(w.check.calls) == 1            # the plan runs nothing
    out = w.post("verify", confirm=True, expect=plan["expect"], command=["rm"])
    assert out["ok"] and out["install"]["last"]["state"] == "verified" and out["install"]["can_verify"] is False
    assert len(w.runner.calls) == calls and w.check.calls[-1][0] == CHECK["command"]
    assert w.event("a-1") == "installed, verified" and w.card("a-1") is None and w.card("late")["landing"] == "install"


def test_verify_again_is_refused_in_the_users_language(w):
    w.config({"command": ["./up.sh"]})
    w.run()
    assert w.block()["can_verify"] is False
    (problem,) = w.post("verify", lang="pt")["plan"]["problems"]
    assert problem == "este projeto não tem comando de verificação no projects.json"
    with pytest.raises(FeatureError):
        w.post("verify", confirm=True, expect={})


def test_verify_again_is_not_offered_when_the_code_moved(w):
    w.config(VERIFY)
    w.check.during = lambda: _commit(w.root, "b.py", "y = 1\n", "feat: b")
    assert w.run()["moved"] is True and w.block()["can_verify"] is False


# ---- the default verification
DEFAULT_EVENT = "installed, services running (default verification); it does not prove that the application answers"
THREE = "«api» 0/1 up; unhealthy\n«db» 0/1 up; exited with code 1\n«web» 0/1 up; a container is missing"
THREE_PT = ["«api» 0/1 de pé; healthcheck a falhar", "«db» 0/1 de pé; saiu com o código 1", "«web» 0/1 de pé; falta um contentor"]


def compose(w):
    _commit(w.root, "compose.yaml", "services: {}\n", "chore: compose")
    w.config({})


def test_a_compose_without_verify_uses_the_default(w):
    compose(w)
    w.requests(("a-1", 1.0))
    w.check.result["output"] = "«db» 1/1 running\n«web» 1/1 running, healthy"
    assert w.block()["verification"] == "default" and w.block()["verify"] == "" and w.block()["verify_example"] == ""
    assert w.run()["state"] == "verified" and w.check.calls[-1][0] == install.DEFAULT_VERIFY["command"]
    assert w.event("a-1") == DEFAULT_EVENT and w.card("a-1") is None
    assert w.s.FEATURES._get(w.s.FEATURES._load(), "a-1")["history"][-1]["note"] == "db, web"
    assert w.block()["last"]["services"] == "«db» 1/1 running\n«web» 1/1 running, healthy"
    assert w.block("pt")["last"]["services"] == "«db» 1/1 a correr\n«web» 1/1 a correr, saudável"


def test_the_default_that_fails_keeps_the_card(w):
    compose(w)
    w.run()
    good = w.head()
    _commit(w.root, "b.py", "y = 1\n", "feat: b")
    w.check.result.update(ok=False, output=THREE)
    w.requests(("a-1", 1.0))
    last = w.run()
    assert last["state"] == "verify-failed" and last["back"]["commit"] == good[:12] and last["back"]["default"] is True
    assert w.card("a-1")["land_state"] == "verify-failed"


def test_a_default_failure_is_translated_line_by_line(w):
    compose(w)
    w.check.result.update(ok=False, output=THREE)
    w.run()
    assert w.block("pt")["last"]["output"].split("\n") == THREE_PT and w.block()["last"]["output"] == THREE
    w.config({"command": ["./up.sh"], "verify": CHECK})
    w.run()
    assert w.block("pt")["last"]["output"] == THREE and "output_pt" not in w.block()["last"]   # an own command's output is left alone


def test_the_card_carries_the_failure_in_both_languages(w):
    compose(w)
    w.check.result.update(ok=False, output=THREE)
    w.requests(("a-1", 1.0))
    w.run()
    last = w.extras("a-1")["install"]["last"]
    assert last["output"] == THREE and last["output_pt"].split("\n") == THREE_PT
    w.runner = Runner(rc=1, out="boom", config_rc=1)
    w.run()
    last = w.extras("a-1")["install"]["last"]
    assert last["output"].startswith("docker compose could not read") and last["output_pt"].startswith("o docker compose não conseguiu ler")
    w.runner = Runner()
    w.config({"verify": CHECK})
    w.check.result.update(output="503")
    w.run()
    assert "output_pt" not in w.extras("a-1")["install"]["last"]


def test_the_docker_block_translates_the_last_action(w, monkeypatch):
    compose(w)
    last = {"action": "up", "ok": False, "output": dockerstack.UNREADABLE.format(1), "at": 1.0}
    status = {"error": "", "last": last}
    monkeypatch.setattr(w.s, "STACKS", types.SimpleNamespace(status=lambda path: status, invalidate=lambda p: None))
    assert w.s.docker_block(w.project(), "pt")["last"]["output"].startswith("o docker compose não conseguiu ler")
    assert w.s.docker_block(w.project(), "en")["last"]["output"] == dockerstack.UNREADABLE.format(1)
    assert status["last"] is last and last["output"] == dockerstack.UNREADABLE.format(1)


def test_a_verify_written_later(w):
    compose(w)
    w.requests(("a-1", 1.0))
    w.run()
    assert w.block()["can_verify"] is False and w.card("a-1") is None
    w.config({"verify": CHECK})
    assert w.block()["can_verify"] is True
    w.check.result.update(ok=False, output="503")
    plan = w.post("verify")["plan"]
    w.post("verify", confirm=True, expect=plan["expect"])
    assert w.block()["last"]["state"] == "verify-failed" and w.card("a-1") is None


def test_the_kind_of_verification(w, monkeypatch):
    monkeypatch.setattr(dockerstack.subprocess, "run", lambda *a, **k: pytest.fail("docker ran"))
    (w.root / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    kinds = {}
    for name, entry in (("default", {}), ("own", {"verify": CHECK}), ("none", {"command": ["./up.sh"]})):
        w.config(entry)
        kinds[name] = w.block()["verification"]
        assert bool(w.block()["verify_example"]) is (name == "none")
    assert kinds == {"default": "default", "own": "own", "none": "none"}
    w.config({"verify": "nope"})
    assert w.block()["verification"] == "" and w.block()["error"]
    (w.root / "compose.yaml").unlink()
    w.config({})
    assert w.block()["verification"] == "code"
    monkeypatch.setattr(install.home, "APP_ROOT", w.root)
    w.config({"command": ["./up.sh"]})
    assert w.block()["verification"] == "self" and w.block()["verify_example"] == ""


def test_a_moved_head_without_verify_is_still_to_install(w):
    w.config({"command": ["./up.sh"]})
    w.requests(("a-1", 1.0))
    real = w.runner
    w.runner = lambda *a, **k: (_commit(w.root, "b.py", "y = 1\n", "feat: b"), real(*a, **k))[1]
    last = w.run()
    assert last["moved"] is True and last["unchecked"] is True
    assert w.card("a-1")["landing"] == "install" and "land_state" not in w.card("a-1")


@pytest.mark.parametrize("who", ["code", "chief"])
def test_code_only_and_the_chief_close_as_before(w, monkeypatch, who):
    if who == "chief":
        monkeypatch.setattr(install.home, "APP_ROOT", w.root)
        w.config({"command": ["./up.sh"]})
    else:
        w.config({})
        _commit(w.root, "b.py", "y = 1\n", "feat: b")
    w.requests(("a-1", 1.0))
    if who == "code":
        monkeypatch.setattr(w.s, "_installable", lambda path: True)
        monkeypatch.setattr(w.s.install, "plan", lambda *a, **k: {"ok": True, "problems": [], "notes": [], "method": "", "verification": "code",
                                                                  "commands": [], "branch": "main", "behind": 0, "verify": None,
                                                                  "expect": {"upstream_head": "", "verify": {}, "command": []}})
    assert w.run()["state"] == "unverified" and w.event("a-1") == "installed, not verified"


def test_no_secret_reaches_the_page_or_the_log(w, tmp_path, monkeypatch):
    import installverify
    compose(w)
    script = tmp_path / "check.py"
    script.write_text(
        "import subprocess, sys\n"
        f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "import composecheck\n"
        "def run(cmd, **kw):\n"
        "    return subprocess.CompletedProcess(cmd, 1, '', 'invalid containerPort: s3cr3t-value')\n"
        "ok, lines = composecheck.check('.', run=run, docker=lambda: 'docker')\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "print('\\n'.join(lines))\n"
        "sys.exit(0 if ok else 1)\n", encoding="utf-8")
    monkeypatch.setitem(install.DEFAULT_VERIFY, "command", [sys.executable, str(script)])
    monkeypatch.setattr(install, "VERIFY_TIMEOUT", 10)
    monkeypatch.setitem(install.DEFAULT_VERIFY, "timeout", 1)
    w.check = lambda *a: installverify.run(*a)
    w.requests(("a-1", 1.0))
    log = lambda: (w.state / "installs.json").read_text(encoding="utf-8")
    assert w.run()["state"] == "verify-failed" and "could not read" in w.block()["last"]["output"]
    assert "s3cr3t" not in str(w.block()) + log()

    w.runner = Runner(rc=1, out="invalid containerPort: s3cr3t-value", config_rc=1)

    def broken(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "invalid containerPort: s3cr3t-value")
    stacks = dockerstack.Stacks(run=broken, docker=lambda: "docker", spawn=inline)
    stacks._last[str(w.root)] = {"action": "up", "ok": False, "output": dockerstack.UNREADABLE.format(1), "at": 1.0}
    monkeypatch.setattr(w.s, "STACKS", stacks)
    assert w.run()["state"] == "failed"
    seen = str(w.block()) + str(w.s.docker_block(w.project(), "pt")) + log() + str(w.extras("a-1"))
    assert "s3cr3t" not in seen and "não conseguiu ler" in w.block("pt")["last"]["output"]


@pytest.mark.parametrize("text", ['{"install": {"Alfa": {"command": ["./up.sh"]} "x": 1}}', "[1]"])
def test_an_unreadable_projects_json_never_passes_for_no_verify(w, text):
    compose(w)
    (w.state / "projects.json").write_text(text, encoding="utf-8")
    block = w.block()
    assert block["error"].startswith("projects.json cannot be read") and block["verification"] == "" and block["verify"] == ""
    assert "projects.json não se lê" in w.block("pt")["error"]
    plan = w.post()["plan"]
    assert not plan["ok"] and plan["problems"][0] == block["error"] and plan["commands"] == [] and plan["verify"] is None
    with pytest.raises(w.s.FeatureError, match="cannot be read"):
        w.post(confirm=True, expect=plan["expect"])
    assert w.runner.calls == [] and w.check.calls == [] and w.s._installable(str(w.root))     # the card does not close by itself


def test_no_projects_json_is_not_an_unreadable_one(w):
    compose(w)
    (w.state / "projects.json").unlink(missing_ok=True)
    assert w.block()["error"] == "" and w.block()["verification"] == "default"
