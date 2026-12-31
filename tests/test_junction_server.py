"""The junction test on the server: routes, what the card carries, the project page, start-up."""
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "app", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import chief  # noqa: E402
import integrate  # noqa: E402
import junction  # noqa: E402
import procs  # noqa: E402
import projectpage  # noqa: E402
import projectview  # noqa: E402
from i18n import translate  # noqa: E402
from test_junction import LINUX, py  # noqa: E402
from test_junction_flow import SLEEPER, moved, red, w  # noqa: E402,F401
from test_integrate import _commit, _g  # noqa: E402

PROCESS = {"pid": 4242, "pid_start": "77", "worktree": "/secret/place", "owner": 4243, "owner_start": "78"}


@pytest.fixture
def server(w, monkeypatch):  # noqa: F811
    import server as s
    monkeypatch.setattr(s, "DEMO", False)
    monkeypatch.setattr(s, "FEATURES", w.fs)
    monkeypatch.setattr(s, "CARD_FACTS", projectpage.TtlCache(ttl_s=30))
    monkeypatch.setattr(chief, "HOME", w.home)
    monkeypatch.setattr(chief, "STATE", w.home / "state")
    monkeypatch.setattr(chief, "load_projects", lambda: [{"name": "Alfa", "path": str(w.root)}])
    return s


def card(s, fid):
    every = s.FEATURES.list()
    (f,) = [x for x in s._shown(every, {"Alfa"}, "ws-now")[0] if x["id"] == fid]
    f["artifacts"] = {}
    return {**f, **s._card_extras(f, {}, every)}


def act(s, fid, body, action="integrate", **kw):
    return s.Handler._feature_action(fid, action, body, **kw)


def test_the_routes_pass_only_true_flags(server, monkeypatch):
    seen = []
    monkeypatch.setattr(server.FEATURES, "integrate_plan", lambda fid, **kw: seen.append(kw) or {"testing": True})
    monkeypatch.setattr(server.FEATURES, "integrate", lambda fid, expect, **kw: seen.append((expect, kw)) or {"id": fid})
    monkeypatch.setattr(server.FEATURES, "cancel_junction", lambda fid: seen.append("cancel") or {"id": fid})
    assert act(server, "a-1", {}) == {"plan": {"testing": True}}
    act(server, "a-1", {"again": True})
    act(server, "a-1", {"anyway": True})
    act(server, "a-1", {"again": "yes", "anyway": 1, "command": ["rm"], "timeout": 5})
    act(server, "a-1", {"confirm": True, "expect": {"head": "1"}, "anyway": True})
    act(server, "a-1", {"confirm": True, "expect": {"head": "1"}, "anyway": "true"})
    act(server, "a-1", {}, "junction-cancel")
    assert seen == [{}, {"again": True}, {"anyway": True}, {}, ({"head": "1"}, {"anyway": True}), ({"head": "1"}, {}), "cancel"]


def test_the_card_shows_the_result(server, w):  # noqa: F811
    fid = red(w)
    c = card(server, fid)
    assert c["landing"] == "integrate" and "testing" not in c
    assert c["junction"]["state"] == "failed" and c["junction"]["stale"] is False and c["junction"]["numbers"]["failed"] == 1
    assert Path(c["junction"]["log"]).is_file()
    w.config([])
    assert card(server, fid)["junction"]["config_error"] == junction.CFG_NOT_OBJECT


def test_the_card_never_shows_process_data(server, w, monkeypatch, capsys):  # noqa: F811
    fid = moved(w)
    w.command(py(SLEEPER))
    w.fs.integrate_plan(fid)
    w.running(fid)
    fs = w.fs._load()
    w.fs._get(fs, fid)["junction"].update(PROCESS)
    w.fs._save(fs)
    c = card(server, fid)
    assert c["testing"] is True and c["junction"]["state"] == "running"

    def clean(obj):
        text = json.dumps(obj)
        assert "/secret/place" not in text and "pid" not in text and "owner" not in text
    clean(c)
    clean(server._feats_with_cost({}))
    clean(projectview.requests_view("Alfa", server._feats_with_cost({})))
    monkeypatch.setattr(server, "_card_extras", lambda *a: 1 / 0)          # the extras fail: the card has no result, never the raw one
    state = server._build_state_uncached()
    (f,) = [x for x in state["features"] if x["id"] == fid]
    assert f["testing"] is True and "junction" not in f
    clean(f)
    assert "ZeroDivisionError" in capsys.readouterr().err
    out = act(server, fid, {}, "junction-cancel")                          # the answer to a click holds the request
    assert out["id"] == fid and "junction" not in out


def test_a_request_finished_without_integrating_still_shows_its_test(server, w, monkeypatch):  # noqa: F811
    """«Integrate…» stays on the card in «Done» and starts the same test: how it goes, its result and its buttons have to be there."""
    monkeypatch.setattr(server, "_in_scope", lambda f, session, every=(): True)
    fid = moved(w)
    w.fs.skip_landing(fid, "integrate")
    c = card(server, fid)
    assert "landing" not in c and "testing" not in c and "junction" not in c and c["finish"]["exists"]
    w.command(py(SLEEPER))
    assert act(server, fid, {}) == {"plan": {"testing": True}}
    w.running(fid)
    c = card(server, fid)
    assert c["testing"] is True and c["junction"]["state"] == "running" and "landing" not in c
    act(server, fid, {}, "junction-cancel")
    c = card(server, fid)
    assert "testing" not in c and c["junction"]["state"] == "cancelled" and c["junction"]["stale"] is False
    w.runner.wait(fid, 20)
    w.command(py("import sys; print('1 failed, 4 passed in 0.01s'); sys.exit(1)"))
    w.test_it(fid)
    c = card(server, fid)
    assert c["junction"]["state"] == "failed" and c["junction"]["numbers"]["failed"] == 1
    plan = act(server, fid, {"anyway": True})["plan"]
    act(server, fid, {"confirm": True, "expect": plan["expect"], "anyway": True})
    assert "integrated despite the junction test" in w.events(fid)


def test_a_running_test_keeps_its_card_in_a_later_session(server, w, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "_in_scope", lambda f, session, every=(): False)
    fid = moved(w)
    w.fs.skip_landing(fid, "integrate")
    assert server._shown(server.FEATURES.list(), {"Alfa"}, "ws-now") == ([], 1)
    w.command(py(SLEEPER))
    w.fs.integrate_plan(fid)
    shown, earlier = server._shown(server.FEATURES.list(), {"Alfa"}, "ws-now")
    assert [f["id"] for f in shown] == [fid] and earlier == 0


def test_a_moved_target_shows_as_stale(server, w):  # noqa: F811
    fid = red(w)
    assert card(server, fid)["junction"]["stale"] is False
    _commit(w.root, "late.py", "1\n", "moved")
    server.CARD_FACTS = projectpage.TtlCache(ttl_s=30)
    assert card(server, fid)["junction"]["stale"] is True


def test_the_project_page_counts_it_as_working():
    f = {"id": "a", "title": "A", "project": "Alfa", "status": "done", "landing": "integrate"}
    p = {"name": "Alfa", "path": "/p"}
    assert projectpage.project_row(p, {}, [f], 0, 0.0)["attention"] == projectpage.rank(["awaiting"])
    assert projectpage.project_row(p, {}, [{**f, "testing": True}], 0, 0.0)["attention"] == projectpage.rank(["working"])
    rows = projectview.requests_view("Alfa", [f, {**f, "id": "b", "testing": True}])["open"]
    assert [r["testing"] for r in rows] == [False, True]


def test_no_route_writes_the_command(server, w):  # noqa: F811
    fid = moved(w)
    before = (w.home / "projects.json").read_bytes()
    w.command(py("pass"))
    kept = (w.home / "projects.json").read_bytes()
    assert before != kept
    act(server, fid, {"command": ["evil"], "timeout": 10, "tests": {"Alfa": {"command": "evil"}}})
    w.runner.wait(fid, 30)
    assert (w.home / "projects.json").read_bytes() == kept and w.rec(fid)["state"] == "passed"
    src = (ROOT / "scripts" / "settings.py").read_text(encoding="utf-8")
    assert '"tests"' not in src


# ---------------------------------------------------------------- language
def test_the_plan_is_translated(server, w):  # noqa: F811
    pt = lambda m: translate(m, "pt")  # noqa: E731
    still = w.request("Still", {"n.py": "1\n"})
    assert act(server, still, {})["plan"]["notes"] == [junction.NOTE_NOT_NEEDED]
    assert act(server, still, {}, lang="pt")["plan"]["notes"] == [pt(junction.NOTE_NOT_NEEDED)] != [junction.NOTE_NOT_NEEDED]
    fid = red(w)
    assert act(server, fid, {}, lang="pt")["plan"]["problems"] == [pt(junction.WHY["failed"])]
    w.config({})
    assert act(server, fid, {}, lang="pt")["plan"]["notes"] == [pt(junction.NOTE_NO_COMMAND)]
    w.config([])
    assert act(server, fid, {}, lang="pt")["plan"]["problems"] == [pt(junction.CFG_NOT_OBJECT)]
    (w.home / "projects.json").write_text("{", encoding="utf-8")
    assert act(server, fid, {}, lang="pt")["plan"]["problems"] == [pt(junction.CFG_UNREADABLE)]
    assert act(server, fid, {})["plan"]["problems"] == [junction.CFG_UNREADABLE]


def test_the_push_note_and_a_running_test_go_through_the_route(server, monkeypatch):
    monkeypatch.setattr(server.FEATURES, "integrate_plan", lambda fid, **kw: {"ok": True, "problems": [], "notes": [junction.NOTE_PUSH]})
    assert act(server, "a-1", {}, lang="pt")["plan"]["notes"] == [translate(junction.NOTE_PUSH, "pt")]
    monkeypatch.setattr(server.FEATURES, "integrate_plan", lambda fid, **kw: {"testing": True})
    assert act(server, "a-1", {}, lang="pt") == {"plan": {"testing": True}}


def test_every_problem_of_the_integration_plan_is_translated(w):  # noqa: F811
    fid = w.request("Trouble", {".env": "K=1\n"})
    work, branch = w.fs._dir(fid) / "work", f"feat/{fid}"
    said = []

    def problems(b=branch, **kw):
        said.extend(integrate.plan(w.root, work, b, **kw)["problems"])
    problems(secret_paths=lambda names: names)
    (w.root / "a.py").write_text("mine", encoding="utf-8")
    (work / "more.py").write_text("1", encoding="utf-8")
    problems()
    _g(w.root, "checkout", "-q", "--", "a.py")
    (w.root / ".git" / "MERGE_HEAD").write_text(_g(w.root, "rev-parse", branch) + "\n", encoding="utf-8")
    problems()
    (w.root / ".git" / "MERGE_HEAD").unlink()
    _g(w.root, "checkout", "-q", "--detach")
    problems()
    _g(w.root, "checkout", "-q", "main")
    problems("main")
    problems("feat/none-1")
    (work / "more.py").unlink()
    _g(w.root, "merge", "-q", "--no-ff", "-m", "m", branch)
    _g(w.root, "push", "-q")
    problems()
    _g(w.root, "worktree", "remove", "--force", str(work))
    _g(w.root, "checkout", "-q", branch)
    problems()
    assert len(set(said)) >= 9
    for m in said:
        assert translate(m, "pt") != m, m


# ---------------------------------------------------------------- start-up
def test_recovery_runs_between_the_port_and_the_ticker(server, w, monkeypatch):  # noqa: F811
    order = []

    class Listening:
        def __init__(self, *_a):
            order.append("port")

        def serve_forever(self):
            order.append("serve")

    class Thread:
        def __init__(self, target=None, **_kw):
            self.target = target

        def start(self):
            order.append("ticker" if self.target is server._ticker else "other")
    monkeypatch.setattr(server, "ThreadingHTTPServer", Listening)
    monkeypatch.setattr(server.threading, "Thread", Thread)
    monkeypatch.setattr(server.atexit, "register", lambda *a: None)
    monkeypatch.setattr(server.home, "ensure", lambda h: None)
    monkeypatch.setattr(server.control, "announce", lambda *a: None)
    monkeypatch.setattr(server.FEATURES, "publish_approved", lambda: 0)
    monkeypatch.setattr(server.FEATURES, "recover_junctions", lambda: order.append("recover") or 1 / 0)      # and a failure stops nothing
    monkeypatch.setattr(server, "SERVER", None)
    monkeypatch.setattr(server, "PORT", server.PORT)
    monkeypatch.setattr(sys, "argv", ["server.py", "--port", "1"])
    server.main()
    assert order == ["port", "recover", "ticker", "serve"]

    def taken(*_a):
        raise OSError("address already in use")
    order.clear()
    monkeypatch.setattr(server, "ThreadingHTTPServer", taken)
    with pytest.raises(OSError):
        server.main()
    assert order == []


@LINUX
def test_a_busy_port_leaves_the_running_test_alone(tmp_path):
    suite = subprocess.Popen(py(SLEEPER), start_new_session=True, stdin=subprocess.DEVNULL)
    try:
        home = tmp_path / "home"
        (home / "state").mkdir(parents=True)
        (home / "projects.json").write_text('{"vault": "", "roots": []}', encoding="utf-8")
        rec = {"run": "r1", "state": "running", "pid": suite.pid, "pid_start": procs.process_start(suite.pid), "worktree": "",
               "owner": 2 ** 22 + 1, "owner_start": "1", "into": "main", "into_head": "a", "branch_head": "b"}
        f = {"id": "a-1", "title": "A", "project": "Alfa", "status": "done", "stage": "review", "kind": "feature", "path": str(tmp_path / "none"),
             "history": [], "rev": {}, "worker_id": "", "created": "2026-01-01T00:00:00", "landing": "closed", "junction": rec}
        (home / "state" / "features.json").write_text(json.dumps([f]), encoding="utf-8")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            env = {k: v for k, v in os.environ.items() if not k.startswith("CHIEF_")}
            r = subprocess.run([sys.executable, str(ROOT / "app" / "server.py"), "--home", str(home), "--port", str(s.getsockname()[1])],
                               capture_output=True, text=True, timeout=60, env=env)
        assert r.returncode != 0 and "in use" in r.stderr
        assert suite.poll() is None
        assert json.loads((home / "state" / "features.json").read_text(encoding="utf-8"))[0]["junction"] == rec
    finally:
        suite.kill()
        suite.wait()


def test_the_demo_has_no_runner(tmp_path):
    code = ("import sys; sys.argv = ['server.py', '--demo']; sys.path[:0] = ['app', 'scripts']; import server; "
            "print('RUNNER', server.JUNCTIONS, server.FEATURES._junctions)")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHIEF_")}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60, env=env)
    assert "RUNNER None None" in r.stdout, r.stderr


def test_the_real_server_has_one(server):
    assert isinstance(server.JUNCTIONS, junction.Junctions)
