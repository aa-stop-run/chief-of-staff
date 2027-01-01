"""API errors through the server (app/server.py, in process): the sessions are read again before a restart, and nothing is announced as «waiting for you»."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "app", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
import chief  # noqa: E402
import workerask  # noqa: E402
from alerts import Alerts  # noqa: E402
from features import FeatureError, Features  # noqa: E402
from i18n import translate  # noqa: E402
from test_auto_review import Fake  # noqa: E402
from test_workerask import BASH  # noqa: E402

LONG_AGO = (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
ERROR = {"at": LONG_AGO, "temporary": True, "text": "API Error: Connection lost"}


class Stop(BaseException):
    """Ends the ticker's endless loop."""


@pytest.fixture
def server(tmp_path, monkeypatch):
    import server as s
    fake = Fake()
    monkeypatch.setattr(s, "FEATURES", Features(tmp_path, fake.launch, s._is_active, is_busy=s._is_busy, on_release=lambda w: None,
                                                live_known=lambda: s._live["map"] is not None, asking=s._asking,
                                                background=s._in_background,
                                                api_error=lambda w: ERROR if w == "w1" else None))
    monkeypatch.setattr(chief, "STATE", tmp_path)
    monkeypatch.setattr(s, "_live", {"map": {"w1": "idle"}})
    monkeypatch.setattr(chief, "sessions_checked", lambda: [{"id": "w1", "state": "idle"}])
    s.fake = fake
    return s


def waiting(s):
    f = s.FEATURES.create("Alfa", "Login", "x", None)
    assert s.FEATURES.list()[0]["api_wait"]["n"] == 1
    return f


def test_the_server_gives_the_reader_and_the_questions_to_the_requests():
    import server as s
    assert s.FEATURES._api_error is chief.worker_api_error or s.DEMO
    assert s.FEATURES._asking is s._asking and s.FEATURES._background is s._in_background


def test_the_ticker_restarts_the_phase_even_when_the_restart_after_a_limit_is_off(server, monkeypatch):
    waiting(server)
    naps = []

    def sleep(_):
        naps.append(1)
        if len(naps) > 1:
            raise Stop
    monkeypatch.setattr(server.time, "sleep", sleep)
    monkeypatch.setitem(chief.CFG, "resume_after_limit", False)
    for name in ("_refresh_usage", "build_state"):
        monkeypatch.setattr(server, name, lambda: None)
    monkeypatch.setattr(chief, "refresh_health", lambda: None)
    monkeypatch.setattr(server.SESSIONS, "heartbeat", lambda: None)
    monkeypatch.setattr(chief, "vault_enabled", lambda: False)
    with pytest.raises(Stop):
        server._ticker()
    assert len(server.fake.calls) == 2


@pytest.mark.parametrize("now", [None, [{"id": "w1", "state": "working"}]])
def test_the_sessions_are_read_again_right_before_the_restart(server, monkeypatch, now):
    waiting(server)
    monkeypatch.setattr(chief, "sessions_checked", lambda: now)       # it cannot be read any more, or the worker woke up
    server._retry_api_errors()
    assert len(server.fake.calls) == 1


def test_a_worker_whose_subagent_still_runs_is_left_alone(server, monkeypatch):
    """Claude Code says `state: working, status: idle` for it, which the Chief reads as idle everywhere else."""
    waiting(server)
    monkeypatch.setattr(chief, "sessions_checked", lambda: [{"id": "w1", "state": "working", "status": "idle"}])
    server._retry_api_errors()
    assert len(server.fake.calls) == 1 and server._is_busy("w1") is False and server._in_background("w1") is True
    monkeypatch.setattr(chief, "sessions_checked", lambda: [{"id": "w1", "state": "blocked", "status": "idle"}])      # the real case
    server._look(chief.sessions_checked())
    server._retry_api_errors()
    assert len(server.fake.calls) == 1                                # nothing is due yet: the wait is noted again first
    server.FEATURES.list()
    server._retry_api_errors()
    assert len(server.fake.calls) == 2


def test_sessions_are_not_asked_for_when_nothing_is_due(server, monkeypatch):
    server.FEATURES.create("Alfa", "Login", "x", None)
    monkeypatch.setattr(chief, "sessions_checked", lambda: pytest.fail("not needed"))
    server._retry_api_errors()


def test_a_worker_with_a_pending_request_is_asking(server, monkeypatch):
    rid = workerask.submit(chief.STATE / "asks", BASH)
    (wid,) = [json.loads(p.read_text(encoding="utf-8"))["worker"] for p in (chief.STATE / "asks").glob(f"{rid}.json")]
    monkeypatch.setitem(server._live, "map", {wid: "blocked"})
    assert server._asking(wid) is True and server._asking("w1") is False


# ---- alerts
WORKER = {"id": "w1", "state": "blocked", "project": "P", "name": "spec"}
WAIT = {"worker": "w1", "n": 1}


@pytest.mark.parametrize("request_", [
    {"status": "working", "worker_id": "w1", "api_wait": WAIT},
    {"status": "awaiting", "worker_id": "w0", "qa": [{"n": 1, "api_wait": WAIT}]},
    {"status": "failed", "worker_id": "w1", "api_error": {"worker": "w1", "kind": "unsafe"}}])
def test_a_worker_stopped_at_an_api_error_is_not_said_to_wait_for_you(request_):
    f = {"id": "r", "title": "T", "project": "P", **request_}
    ask = {"id": "a1", "worker": "w1"}
    assert [k for k, *_ in Alerts.items([WORKER], [f])] == (["failed:r"] if f["status"] == "failed" else [])
    assert "ask:a1" in [k for k, *_ in Alerts.items([WORKER], [f], [ask])]


def test_an_old_error_of_another_worker_hides_nothing():
    f = {"id": "r", "title": "T", "project": "P", "status": "working", "worker_id": "w1", "api_error": {"worker": "w0"}}
    assert [k for k, *_ in Alerts.items([WORKER], [f])] == ["blocked:w1"]


def test_the_refusal_is_translated():
    msg = "the previous session is working again: wait for it, or cancel the request"
    assert str(FeatureError(msg)) == msg and "sessão anterior" in translate(msg, "pt")


@pytest.mark.parametrize("kind", ["ship", "release"])
@pytest.mark.parametrize("status", ["failed", "awaiting"])          # awaiting: its result was written and the session is still at the notice
def test_the_banner_leaves_out_a_publication(server, monkeypatch, kind, status):
    monkeypatch.setattr(chief, "worker_limit", lambda w: {"kind": "session", "auto": False, "resume_at": None})
    sessions = [{"id": w, "state": "idle"} for w in ("w1", "w2", "w3")]
    risky = {"id": "a", "kind": kind, "stage": "review", "status": status, "worker_id": "w1"}
    other = {**risky, "id": "b", "stage": "build", "worker_id": "w2"}
    assert [x["id"] for x in server._limited_workers(sessions, [risky, other])] == ["w2", "w3"]      # w3 has no request
