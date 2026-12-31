"""The server turns the scope check on and offers «start now» and «recreate» (app/server.py, in process)."""
import http.client
import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "app"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import chief  # noqa: E402
import projectpage  # noqa: E402
from features import FeatureError  # noqa: E402
from i18n import translate  # noqa: E402
from scope_flow import PLAN_WITHOUT_ADDITION, held_reason  # noqa: E402


class Double:
    def __init__(self):
        self.calls = []

    def start_now(self, fid):
        self.calls.append(("start_now", fid))
        return {"id": fid, "started": True}

    def recreate(self, fid):
        self.calls.append(("recreate", fid))
        if fid == "bad":
            raise FeatureError("not a held request")
        return {"id": fid, "recreated": True}


@pytest.fixture
def web(monkeypatch):
    import server as s
    double = Double()
    monkeypatch.setattr(s, "FEATURES", double)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), s.Handler)
    port = srv.server_address[1]
    monkeypatch.setattr(s, "PORT", port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def post(path, token=True):
        h = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        if token:
            h["X-Token"] = s.TOKEN
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("POST", path, b"{}", h)
        r = c.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    yield post, double
    srv.shutdown()
    srv.server_close()


def test_start_now_and_recreate_call_the_features(web):
    post, double = web
    assert post("/api/features/a-1/start-now")[0] == 200
    assert post("/api/features/a-1/recreate")[0] == 200
    assert double.calls == [("start_now", "a-1"), ("recreate", "a-1")]


def test_the_routes_refuse_without_the_token(web):
    post, double = web
    assert post("/api/features/a-1/start-now", token=False)[0] == 403
    assert post("/api/features/a-1/recreate", token=False)[0] == 403
    assert double.calls == []


def test_a_feature_error_is_the_usual_error_answer(web):
    post, _ = web
    status, out = post("/api/features/bad/recreate")
    assert 400 <= status < 500 and "not a held request" in json.dumps(out)


@pytest.mark.parametrize("value,lexia,other", [(None, False, False), (False, False, False), ([], False, False), (["LexIA"], True, False),
                                               (True, True, True), ("LexIA", False, False)])
def test_scope_check_is_off_unless_the_project_is_chosen(monkeypatch, value, lexia, other):
    monkeypatch.setitem(chief.CFG, "scope_check", value)
    assert (chief.scope_check("LexIA"), chief.scope_check("Alfa")) == (lexia, other)


@pytest.mark.parametrize("message", [
    held_reason({"hold": "scope", "follows": ["a-1"]}), "this request is not waiting for another one",
    PLAN_WITHOUT_ADDITION, "this request was not joined into another one", "this request was already recreated as a-1-r2"])
def test_its_refusals_have_portuguese(message):
    assert translate(message, "pt") != message


@pytest.fixture
def repo_with_branch(tmp_path):
    import server as s
    s._BRANCHES.clear()
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "feat/b-1"], check=True)
    yield tmp_path
    s._BRANCHES.clear()


def test_landed_is_true_for_an_installed_card_or_a_gone_branch(repo_with_branch):
    import server as s
    p = str(repo_with_branch)
    assert s._landed({"id": "a-1", "path": "/nowhere", "landing": "install"}) is True
    assert s._landed({"id": "a-1", "path": "/nowhere", "landing": "closed"}) is True
    assert s._landed({"id": "a-1", "path": p}) is True                   # branch gone from the repo
    assert s._landed({"id": "b-1", "path": p}) is False                  # branch still there
    assert s._landed({"id": "b-1"}) is False                             # no path: keeps waiting


def test_a_branch_merged_by_hand_has_landed_even_if_it_still_exists(repo_with_branch, monkeypatch):
    import server as s
    git = ["git", "-C", str(repo_with_branch), "-c", "user.name=t", "-c", "user.email=t@t"]
    into = subprocess.run([*git, "branch", "--show-current"], check=True, capture_output=True, text=True).stdout.strip()
    for cmd in (["checkout", "-q", "feat/b-1"], ["commit", "-q", "--allow-empty", "-m", "work"], ["checkout", "-q", into]):
        subprocess.run([*git, *cmd], check=True)
    f = {"id": "b-1", "path": str(repo_with_branch), "history": [{"event": "committed"}]}
    monkeypatch.setattr(s, "CARD_FACTS", projectpage.TtlCache(ttl_s=30))
    assert s._landed(f) is False
    subprocess.run([*git, "merge", "-q", "--no-ff", "-m", "m", "feat/b-1"], check=True)
    monkeypatch.setattr(s, "CARD_FACTS", projectpage.TtlCache(ttl_s=30))
    assert s._landed(f) is True


def test_landed_keeps_waiting_when_git_cannot_be_read(tmp_path, monkeypatch):
    import server as s
    s._BRANCHES.clear()
    assert s._landed({"id": "a-1", "path": str(tmp_path / "missing")}) is False   # not a folder
    assert s._landed({"id": "a-1", "path": str(tmp_path)}) is False               # not a repo: git fails
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 10)))
    assert s._landed({"id": "a-1", "path": str(tmp_path)}) is False               # timeout
    assert s._BRANCHES == {}                                                      # failures are never cached


def test_the_branch_list_is_cached_per_project(repo_with_branch, monkeypatch):
    import server as s
    p = str(repo_with_branch)
    assert s._repo_branches(p) == {"feat/b-1"}
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked git again")))
    assert s._repo_branches(p) == {"feat/b-1"}


def test_landed_and_touched_never_raise(monkeypatch):
    import server as s

    def boom(*a, **k):
        raise RuntimeError("git broke")
    monkeypatch.setattr(s, "_repo_branches", boom)
    assert s._landed({"id": "a-1", "path": "/p"}) is False
    import scope
    monkeypatch.setattr(scope, "touched_files", boom)
    assert s._touched({"id": "a-1", "path": "/p"}) == []
    assert s._touched({"id": "a-1"}) == []


def test_touched_passes_the_repo_and_the_request_folder(monkeypatch):
    import server as s
    import scope
    seen = []
    monkeypatch.setattr(scope, "touched_files", lambda f, repo, d: seen.append((repo, d)) or ["x.py"])
    assert s._touched({"id": "a-1", "path": "/p"}) == ["x.py"]
    assert seen == [(Path("/p"), chief.STATE / "features" / "a-1")]
