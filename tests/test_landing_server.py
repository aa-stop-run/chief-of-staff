"""The dashboard keeps a finished request until its work is integrated and installed (app/server.py, in process)."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "app"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import chief  # noqa: E402
import finish  # noqa: E402
import projectpage  # noqa: E402
from features import FeatureError, Features  # noqa: E402
from test_integrate import _g, repo  # noqa: E402,F401
from test_landing import req  # noqa: E402


def done(fid, *events, **kw):
    return req(*events, **{"id": fid, "title": fid, "project": "Alfa", "stage": "review",
                           "closed": {"at": "2026-01-01T00:00:00", "session": "ws-old"}, **kw})


def left(branch, merged=False):
    return {"branch": branch, "exists": True, "merged": merged, "into": "main", "worktree": True, "dirty": 0, "commands": []}


@pytest.fixture
def server(monkeypatch):
    import server as s
    asked = []

    def finish_of(path, work, fid):
        asked.append(fid)
        return left("feat/" + fid)
    monkeypatch.setattr(s, "DEMO", False)
    monkeypatch.setattr(s, "CARD_FACTS", projectpage.TtlCache(ttl_s=30))
    monkeypatch.setattr(finish, "request_branches", lambda p: {"feat/a-1", "feat/a-2", "feat/r-1"})
    monkeypatch.setattr(chief, "request_finish", finish_of)
    monkeypatch.setattr(chief, "load_projects", lambda: [{"name": "Alfa", "path": "/p/alfa"}])
    monkeypatch.setattr(s, "install_block", lambda p, lang: {"method": "compose", "command": "", "error": "", "busy": None, "last": None})
    s.asked = asked
    return s


def test_the_branches_a_repo_still_has_are_read_in_one_go(repo):  # noqa: F811
    root, _ = repo
    _g(root, "branch", "other")
    assert finish.request_branches(root) == {"feat/login-1"}
    assert finish.request_branches(Path(root) / "nowhere") == set()


def test_a_finished_request_stays_on_the_dashboard_across_sessions_while_it_lands(server):
    every = [done("a-1"), done("a-2", landing="closed"), done("a-3", "integrated", landing="install")]
    cards, earlier = server._shown(every, {"Alfa"}, "ws-now")
    assert {f["id"]: f.get("landing") for f in cards} == {"a-1": "integrate", "a-3": "install"}
    assert earlier == 1
    assert every[1]["landing"] == "closed"                     # what is stored is never changed by reading it


def test_a_closed_step_never_reaches_the_page(server):
    (card,), _ = server._shown([done("a-2", landing="closed", closed={"at": "", "session": "ws-now"})], {"Alfa"}, "ws-now")
    assert "landing" not in card


def test_a_hidden_project_stays_hidden(server):
    assert server._shown([done("a-1")], set(), "ws-now") == ([], 0)


def test_the_install_step_carries_the_install_block(server):
    card = {**done("a-3", "integrated", landing="install"), "artifacts": {}}
    assert server._card_extras(card, {})["install"]["method"] == "compose"
    assert "install" not in server._card_extras({**done("a-1", landing="integrate"), "artifacts": {}}, {})


def test_no_way_to_install_means_there_is_nothing_left(server, monkeypatch):
    monkeypatch.setattr(server, "install_block", lambda p, lang: {"method": ""})
    assert server._installable("/p/alfa") is False
    assert server._landing_of(done("a-3", "integrated", landing="install")) == ""
    monkeypatch.setattr(server, "install_block", lambda p, lang: {"method": "", "error": "the install entry is invalid"})
    assert server._installable("/p/alfa") is True                              # a mistake to fix, not «nothing to install»
    monkeypatch.setattr(server, "install_block", lambda p, lang: None)         # the demo, or not a git project
    assert server._installable("/p/alfa") is False
    assert server._installable("/p/unknown") is False


def test_git_is_asked_only_about_branches_that_still_exist(server):
    for f in (done("r-1", kind="analysis"), done("gone-1"), done("a-1", status="cancelled")):
        assert server._landing_of(f) == ""
    assert server.asked == []
    assert server._landing_of(done("a-1")) == server._landing_of(done("a-1")) == "integrate"
    assert server.asked == ["a-1"]                              # and once, not at every refresh


def test_a_git_error_on_one_request_keeps_the_others(server, monkeypatch, capsys):
    def finish_of(path, work, fid):
        if fid == "a-1":
            raise OSError("git is broken")
        return left("feat/" + fid)
    monkeypatch.setattr(chief, "request_finish", finish_of)
    cards, _ = server._shown([done("a-1"), done("a-2")], {"Alfa"}, "ws-now")
    assert [f["id"] for f in cards] == ["a-2"]
    assert "git is broken" in capsys.readouterr().err


@pytest.mark.parametrize("ok,closed", [(True, [("/p/alfa", 5.0)]), (False, [])])
def test_an_install_closes_the_step_only_when_it_worked(server, monkeypatch, ok, closed):
    calls, docker = [], []
    monkeypatch.setattr(server.INSTALLS, "status", lambda p: {"busy": None, "last": {"ok": ok, "started": 5.0}})
    monkeypatch.setattr(server.STACKS, "invalidate", docker.append)
    monkeypatch.setattr(server.FEATURES, "installed", lambda p, at, verified=None: calls.append((p, at)) or 1)
    server.INSTALLS.on_done("/p/alfa")
    assert calls == closed and docker == ["/p/alfa"]


def test_the_user_can_end_the_missing_step(server, monkeypatch):
    seen = []
    monkeypatch.setattr(server.FEATURES, "skip_landing", lambda fid, step: seen.append((fid, step)) or {"id": fid})
    server.Handler._feature_action("a-1", "land-skip", {"step": "install"})
    assert seen == [("a-1", "install")]


def test_an_unknown_step_is_refused_in_both_languages(server, tmp_path, monkeypatch):
    from i18n import translate
    fs = Features(tmp_path, None, None)
    fs._save([done("a-1")])
    monkeypatch.setattr(server, "FEATURES", fs)
    with pytest.raises(FeatureError) as e:
        server.Handler._feature_action("a-1", "land-skip", {"step": "nope"})
    assert translate(str(e.value), "pt") != str(e.value)


def test_the_project_pages_see_the_step(server, tmp_path, monkeypatch):
    fs = Features(tmp_path, None, None)
    fs._save([done("a-1"), done("a-2", landing="closed")])
    monkeypatch.setattr(server, "FEATURES", fs)
    assert [f.get("landing") for f in server._feats_with_cost({})] == ["integrate", None]


def test_features_asks_the_server_what_can_be_installed(server):
    assert server.FEATURES._installable("/p/alfa") is True



def test_the_demo_walks_through_accept_and_integrate(tmp_path):
    from test_demo_server import DemoServer
    srv = DemoServer(tmp_path)
    try:
        f = srv.feature("Cart total is off by one cent")
        assert srv.post(f"/api/features/{f['id']}/approve", {})[0] == 200
        assert srv.feature("Cart total is off by one cent")["landing"] == "integrate"
        plan = srv.post(f"/api/features/{f['id']}/integrate", {})[1]["plan"]
        assert srv.post(f"/api/features/{f['id']}/integrate", {"confirm": True, "expect": plan["expect"]})[0] == 200
        assert "landing" not in srv.feature("Cart total is off by one cent")      # the demo installs nothing
    finally:
        srv.stop()


def test_a_failed_integration_is_on_the_card_at_once(server, monkeypatch):
    def fail(fid, expect):
        raise FeatureError("the merge has conflicts")
    monkeypatch.setattr(server.FEATURES, "integrate", fail)
    monkeypatch.setitem(server._cache, "at", 99.0)
    with pytest.raises(FeatureError):
        server.Handler._feature_action("a-1", "integrate", {"confirm": True, "expect": {}})
    assert server._cache["at"] == 0.0            # the next state is a fresh one, not the one from before the attempt
