"""Install, verify and integrate through the server (app/server.py, in process), with real repositories and the install step faked."""
import json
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


def test_without_verify_the_card_closes_as_not_verified(w):
    w.config({"command": ["./up.sh"]})
    w.requests(("a-1", 1.0))
    assert w.run()["state"] == "unverified"
    assert w.event("a-1") == "installed, not verified" and w.card("a-1") is None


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
