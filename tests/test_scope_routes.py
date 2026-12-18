"""The server turns the scope check on and offers «start now» and «recreate» (app/server.py, in process)."""
import http.client
import json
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
import finish  # noqa: E402
from features import FeatureError  # noqa: E402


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


def test_scope_check_is_on_unless_switched_off(monkeypatch):
    monkeypatch.delitem(chief.CFG, "scope_check", raising=False)
    assert chief.scope_check() is True
    monkeypatch.setitem(chief.CFG, "scope_check", False)
    assert chief.scope_check() is False
    monkeypatch.setitem(chief.CFG, "scope_check", True)
    assert chief.scope_check() is True


def test_landed_is_true_for_an_installed_card_or_a_gone_branch(monkeypatch):
    import server as s
    monkeypatch.setattr(chief, "request_branches", lambda p: {"feat/b-1"})
    assert s._landed({"id": "a-1", "path": "/p", "landing": "install"}) is True
    assert s._landed({"id": "a-1", "path": "/p", "landing": "closed"}) is True
    assert s._landed({"id": "a-1", "path": "/p"}) is True                # branch gone from the repo
    assert s._landed({"id": "b-1", "path": "/p"}) is False               # branch still there
    assert s._landed({"id": "b-1"}) is False                             # no path: keeps waiting


def test_landed_and_touched_never_raise(monkeypatch):
    import server as s

    def boom(*a, **k):
        raise RuntimeError("git broke")
    monkeypatch.setattr(chief, "request_branches", boom)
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
    assert finish.branch_of("a-1")
