"""Model profiles with a fallback chain: a phase routed to a profile whose server does not answer runs on the next profile of its
`fallback` chain, or on Anthropic when none answers. A busy profile never makes a phase switch: it waits, as before.

A profile in projects.json: {"qwen": {"settings": "<path>", "max_running": 2, "health": "http://pc:8080/v1/models",
"fallback": "qwen-laptop"}}. `health` is probed with a plain GET (3 s, cached 30 s); any HTTP answer, a 401 included, means up."""
import http.server
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
from features import WORKING, Features  # noqa: E402
from test_auto_review import Fake  # noqa: E402
from test_model_profiles import _to_build  # noqa: E402

HEALTH = "http://h:8080/v1/models"


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    settings = tmp_path / "qwen.settings.json"
    settings.write_text("{}", encoding="utf-8")
    chief._HEALTH.clear()

    def set_(value):
        monkeypatch.setitem(chief.CFG, "model_profiles", value)
    return set_, str(settings)


def _ups(monkeypatch, table: dict):
    monkeypatch.setattr(chief, "profile_up", lambda name: table.get(name, True))


# ---------------------------------------------------------------- configuration
def test_health_and_fallback_are_parsed_and_bad_values_dropped(profiles):
    set_, s = profiles
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "qwen-laptop"},
          "creds": {"settings": s, "health": "http://user:pw@h/", "fallback": 3},
          "ftp": {"settings": s, "health": "ftp://h", "fallback": "bad name; rm"},
          "last": {"settings": s, "fallback": ""}})
    got = chief.model_profiles()
    assert got["qwen"]["health"] == HEALTH and got["qwen"]["fallback"] == "qwen-laptop"
    assert "health" not in got["creds"] and "fallback" not in got["creds"]
    assert "health" not in got["ftp"] and "fallback" not in got["ftp"]
    assert got["last"]["fallback"] == "" and "health" not in got["last"]


# ---------------------------------------------------------------- the probe
class _Server:
    def __init__(self, status=401, delay=0.0):
        status_, delay_ = status, delay

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                time.sleep(delay_)
                self.send_response(status_)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1/models"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_probe_counts_any_http_answer_as_up():
    srv = _Server(401)
    try:
        assert chief._probe(srv.url) is True
    finally:
        srv.close()


def test_probe_refused_is_down():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert chief._probe(f"http://127.0.0.1:{port}/") is False


def test_probe_that_hangs_is_down_within_the_timeout():
    srv = _Server(200, delay=2.0)
    try:
        t = time.time()
        assert chief._probe(srv.url, timeout=0.5) is False
        assert time.time() - t < 1.5
    finally:
        srv.close()


def test_probe_result_is_cached(profiles, monkeypatch):
    set_, s = profiles
    set_({"qwen": {"settings": s, "health": HEALTH}})
    calls = []
    monkeypatch.setattr(chief, "_probe", lambda url, timeout=chief.HEALTH_TIMEOUT_S: calls.append(url) or True)
    now = [1000.0]
    monkeypatch.setattr(chief.time, "time", lambda: now[0])
    assert chief.profile_up("qwen") and chief.profile_up("qwen")
    assert len(calls) == 1
    now[0] += chief.HEALTH_TTL_S + 1
    assert chief.profile_up("qwen")
    assert len(calls) == 2


def test_a_profile_without_health_is_up_and_never_probed(profiles, monkeypatch):
    set_, s = profiles
    set_({"qwen": {"settings": s}})
    monkeypatch.setattr(chief, "_probe", lambda *a, **k: pytest.fail("probed"))
    assert chief.profile_up("qwen") is True


# ---------------------------------------------------------------- the chain
def test_resolve_walks_the_chain(profiles, monkeypatch):
    set_, s = profiles
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "qwen-laptop"},
          "qwen-laptop": {"settings": s, "health": HEALTH, "fallback": ""}})
    _ups(monkeypatch, {"qwen": True})
    assert chief.resolve_profile("qwen") == ("qwen", [])
    _ups(monkeypatch, {"qwen": False, "qwen-laptop": True})
    assert chief.resolve_profile("qwen") == ("qwen-laptop", ["qwen"])
    _ups(monkeypatch, {"qwen": False, "qwen-laptop": False})
    assert chief.resolve_profile("qwen") == ("", ["qwen", "qwen-laptop"])
    assert chief.resolve_profile("opus") == ("opus", [])
    assert chief.resolve_profile(None) == (None, [])


def test_resolve_ends_at_anthropic_on_unknown_cycle_or_missing_fallback(profiles, monkeypatch):
    set_, s = profiles
    set_({"a": {"settings": s, "health": HEALTH, "fallback": "b"}, "b": {"settings": s, "health": HEALTH, "fallback": "a"},
          "c": {"settings": s, "health": HEALTH, "fallback": "ghost"}, "d": {"settings": s, "health": HEALTH},
          "e": {"settings": s}})
    _ups(monkeypatch, {"a": False, "b": False, "c": False, "d": False})
    assert chief.resolve_profile("a") == ("", ["a", "b"])
    assert chief.resolve_profile("c") == ("", ["c"])
    assert chief.resolve_profile("d") == ("", ["d"])
    assert chief.resolve_profile("e") == ("e", [])


# ---------------------------------------------------------------- requests follow the chain
def _world(tmp_path, table, cap=None):
    """Builds route to `qwen`; `table[model]` is what the resolver answers (mutable by the test)."""
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)

    route_step = lambda step, m="", kind="": ("qwen" if step.get("phase") == "build" else (m or None), None)  # noqa: E731
    caps = cap or {"qwen": 2, "qwen-laptop": 1}
    fs = Features(tmp_path, launch, fake.is_active, auto_review=True, route_step=route_step, slots=caps.get,
                  resolve=lambda m: table.get(m, (m, [])))
    return fs, fake, calls


def _get(fs, fid):
    return next(x for x in fs.list() if x["id"] == fid)


def test_a_phase_runs_on_qwen_when_it_is_up(tmp_path):
    fs, fake, calls = _world(tmp_path, {})
    a = _to_build(fs, fake, tmp_path, "One")
    assert calls[-1] == ("one-build", "qwen") and a["profile"] == "qwen"
    assert not any(h["event"] == "model unavailable" for h in a["history"])


def test_qwen_down_runs_on_the_laptop_and_says_so(tmp_path):
    fs, fake, calls = _world(tmp_path, {"qwen": ("qwen-laptop", ["qwen"])})
    a = _to_build(fs, fake, tmp_path, "One")
    assert calls[-1] == ("one-build", "qwen-laptop") and a["profile"] == "qwen-laptop"
    notes = [h["note"] for h in a["history"] if h["event"] == "model unavailable"]
    assert notes == ["qwen unavailable → qwen-laptop"]


@pytest.mark.parametrize("request_model, launched", [("sonnet", "sonnet"), (None, None), ("qwen", None)])
def test_both_down_runs_on_the_request_model_or_claude_default(tmp_path, request_model, launched):
    down = ("", ["qwen", "qwen-laptop"])
    fs, fake, calls = _world(tmp_path, {"qwen": down})
    f = fs.create("Alfa", "One", "x", request_model, kind="maintenance")
    from test_auto_review import REVIEW_OK, finish_stage
    finish_stage(fs, fake, tmp_path, f["id"], "plan.md")
    finish_stage(fs, fake, tmp_path, f["id"], "plan-review.md", REVIEW_OK)
    fs.approve(f["id"])
    f = _get(fs, f["id"])
    assert calls[-1] == ("one-build", launched) and "profile" not in f
    assert any(h["note"] == f"qwen, qwen-laptop unavailable → {launched or 'Anthropic'}" for h in f["history"])


def test_busy_qwen_makes_the_phase_wait_not_switch(tmp_path):
    fs, fake, calls = _world(tmp_path, {})
    _to_build(fs, fake, tmp_path, "One")
    _to_build(fs, fake, tmp_path, "Two")
    c = _to_build(fs, fake, tmp_path, "Three")
    assert c["status"] == WORKING and c["queued"]["model"] == "qwen" and c["queued"]["routed"] == "qwen"
    assert not any(label == "three-build" for label, _ in calls)


def test_a_phase_waiting_for_qwen_moves_on_when_qwen_goes_down(tmp_path):
    table = {}
    fs, fake, calls = _world(tmp_path, table)
    _to_build(fs, fake, tmp_path, "One")
    _to_build(fs, fake, tmp_path, "Two")
    c = _to_build(fs, fake, tmp_path, "Three")
    assert c.get("queued")
    table["qwen"] = ("qwen-laptop", ["qwen"])                   # the PC goes off while both builds still "run"
    assert fs.start_queued() == [c["id"]]
    assert calls[-1] == ("three-build", "qwen-laptop")
    assert _get(fs, c["id"])["profile"] == "qwen-laptop"


def test_a_phase_waiting_for_the_laptop_moves_to_anthropic_when_it_goes_down(tmp_path):
    table = {"qwen": ("qwen-laptop", ["qwen"])}
    fs, fake, calls = _world(tmp_path, table)
    _to_build(fs, fake, tmp_path, "One")                          # holds the laptop's only slot
    b = _to_build(fs, fake, tmp_path, "Two")
    assert b["queued"]["model"] == "qwen-laptop" and b["queued"]["routed"] == "qwen"
    table["qwen"] = ("", ["qwen", "qwen-laptop"])
    assert fs.start_queued() == [b["id"]]
    assert calls[-1] == ("two-build", None)


def test_ask_the_worker_is_resolved_too(tmp_path):
    fs, fake, calls = _world(tmp_path, {"qwen": ("qwen-laptop", ["qwen"])})
    f = fs.create("Alfa", "One", "x", "qwen", kind="maintenance")
    fs.ask(f["id"], "What is it about?")
    assert calls[-1][1] == "qwen-laptop"


def test_without_resolve_nothing_changes(tmp_path):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)
    fs = Features(tmp_path, launch, fake.is_active, auto_review=True,
                  route_step=lambda step, m="", kind="": ("qwen", None), slots={"qwen": 2}.get)
    _to_build(fs, fake, tmp_path, "One")
    assert calls[-1] == ("one-build", "qwen")


# ---------------------------------------------------------------- review fixes
@pytest.mark.parametrize("status", [502, 503, 504])
def test_a_gateway_error_answer_is_down(status):
    srv = _Server(status)                                  # a proxy or gateway in front of a dead server answers like this
    try:
        assert chief._probe(srv.url) is False
    finally:
        srv.close()


def test_the_probe_ignores_proxy_settings(monkeypatch):
    srv = _Server(401)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")          # nothing listens there: going through it would fail
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    try:
        assert chief._probe(srv.url) is True
    finally:
        srv.close()


def test_the_probe_has_a_hard_deadline_whatever_blocks(monkeypatch):
    monkeypatch.setattr(chief, "_probe_once", lambda url, timeout: time.sleep(3) or True)   # e.g. a DNS lookup that hangs
    t = time.time()
    assert chief._probe("http://h/", timeout=0.3) is False
    assert time.time() - t < 1.5


def test_refresh_health_warms_the_cache_so_resolving_never_probes(profiles, monkeypatch):
    set_, s = profiles
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "qwen-laptop"},
          "qwen-laptop": {"settings": s, "health": "http://laptop:8080/v1/models", "fallback": ""}})
    seen = []
    monkeypatch.setattr(chief, "_probe", lambda url, timeout=chief.HEALTH_TIMEOUT_S: seen.append(url) or url == HEALTH)
    chief.refresh_health()
    assert sorted(seen) == sorted([HEALTH, "http://laptop:8080/v1/models"])
    monkeypatch.setattr(chief, "_probe", lambda *a, **k: pytest.fail("probed while resolving"))
    assert chief.resolve_profile("qwen") == ("qwen", [])


def test_a_fallback_may_name_a_built_in_model(profiles, monkeypatch):
    set_, s = profiles
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "sonnet"}})
    _ups(monkeypatch, {"qwen": False})
    assert chief.resolve_profile("qwen") == ("sonnet", ["qwen"])


def test_a_queued_phase_says_what_it_now_waits_for(tmp_path):
    table = {"qwen": ("qwen-laptop", ["qwen"])}
    fs, fake, calls = _world(tmp_path, table, cap={"qwen": 1, "qwen-laptop": 1})
    _to_build(fs, fake, tmp_path, "One")                          # the PC is off: holds the laptop's only slot
    b = _to_build(fs, fake, tmp_path, "Two")
    assert b["queued"]["model"] == "qwen-laptop"
    table["qwen"] = ("qwen", [])                                   # the PC is back...
    c = _to_build(fs, fake, tmp_path, "Three")                    # ...and a newer request takes its only slot first
    assert c["profile"] == "qwen"
    assert fs.start_queued() == []
    b = _get(fs, b["id"])
    assert b["queued"]["model"] == "qwen" and b["queued"]["routed"] == "qwen"
    assert fs.start_queued() == []
    assert [h["event"] for h in _get(fs, b["id"])["history"]].count("waiting for qwen") == 1


# ---------------------------------------------------------------- no fallback to Anthropic: the phase waits
def test_without_anthropic_fallback_a_chain_all_down_says_wait(profiles, monkeypatch):
    set_, s = profiles
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "qwen-laptop"},
          "qwen-laptop": {"settings": s, "health": HEALTH, "fallback": ""},
          "q2": {"settings": s, "health": HEALTH, "fallback": "sonnet"}})
    monkeypatch.setitem(chief.CFG, "anthropic_fallback", False)
    _ups(monkeypatch, {"qwen": False, "qwen-laptop": False, "q2": False})
    assert chief.resolve_profile("qwen") == (False, ["qwen", "qwen-laptop"])
    assert chief.resolve_profile("q2") == (False, ["q2"])          # a menu model is Anthropic too
    _ups(monkeypatch, {"qwen": False, "qwen-laptop": True})
    assert chief.resolve_profile("qwen") == ("qwen-laptop", ["qwen"])
    assert chief.resolve_profile("opus") == ("opus", [])          # a phase routed to Anthropic is untouched


def test_anthropic_fallback_is_on_by_default(profiles, monkeypatch):
    set_, s = profiles
    set_({"qwen": {"settings": s, "health": HEALTH}})
    monkeypatch.delitem(chief.CFG, "anthropic_fallback", raising=False)
    _ups(monkeypatch, {"qwen": False})
    assert chief.resolve_profile("qwen") == ("", ["qwen"])


def test_all_down_without_anthropic_fallback_the_phase_waits_and_starts_when_one_is_back(tmp_path):
    table = {"qwen": (False, ["qwen", "qwen-laptop"])}
    fs, fake, calls = _world(tmp_path, table)
    a = _to_build(fs, fake, tmp_path, "One")
    assert not any(label == "one-build" for label, _ in calls)
    assert a["status"] == WORKING and a["queued"]["routed"] == "qwen" and "profile" not in a
    assert any(h["note"] == "qwen, qwen-laptop unavailable → waiting" for h in a["history"])
    assert fs.start_queued() == []                                  # still down: nothing launched, nothing logged again
    assert [h["event"] for h in _get(fs, a["id"])["history"]].count("model unavailable") == 1
    table["qwen"] = ("qwen-laptop", ["qwen"])                        # the laptop comes back
    assert fs.start_queued() == [a["id"]]
    assert calls[-1] == ("one-build", "qwen-laptop") and _get(fs, a["id"])["profile"] == "qwen-laptop"


def test_a_waiting_phase_says_which_servers_are_down_and_forgets_it_when_one_is_back(tmp_path):
    """The card said «no slot is free yet» while both servers were off (seen on the server on 2026-12-23)."""
    table = {"qwen": (False, ["qwen", "qwen-laptop"])}
    fs, fake, calls = _world(tmp_path, table)
    a = _to_build(fs, fake, tmp_path, "One")
    assert a["queued"]["down"] == ["qwen", "qwen-laptop"]
    table["qwen"] = ("qwen", [])                                     # back, but its slots are taken
    fs._slots = lambda model: 0 if model == "qwen" else None
    fs._slot_taken = lambda fs_, f, model: model == "qwen"
    assert fs.start_queued() == []
    assert "down" not in _get(fs, a["id"])["queued"]


def test_a_phase_that_went_down_while_waiting_says_so(tmp_path):
    table = {}
    fs, fake, calls = _world(tmp_path, table, cap={"qwen": 1})
    _to_build(fs, fake, tmp_path, "One")                             # holds qwen's slot
    b = _to_build(fs, fake, tmp_path, "Two")
    assert "down" not in b["queued"]
    table["qwen"] = (False, ["qwen", "qwen-laptop"])
    assert fs.start_queued() == []
    assert _get(fs, b["id"])["queued"]["down"] == ["qwen", "qwen-laptop"]


def test_a_request_on_a_down_profile_does_not_fall_back_to_anthropic(tmp_path):
    down = (False, ["qwen", "qwen-laptop"])
    fs, fake, calls = _world(tmp_path, {"qwen": down})
    f = fs.create("Alfa", "One", "x", "qwen", kind="maintenance")
    assert not calls and _get(fs, f["id"]).get("queued")            # its first phase waits too


def test_ask_the_worker_follows_the_model_chosen_on_the_card_for_the_current_phase(tmp_path):
    """Seen on the server: a request moved to opus refused «Ask the worker» because the `qa` routing still said qwen (down)."""
    down = {"qwen": (False, ["qwen", "qwen-laptop"])}
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)
    fs = Features(tmp_path, launch, fake.is_active, route=lambda phase, m="": ("qwen" if phase == "qa" else (m or None), None),
                  resolve=lambda m: down.get(m, (m, [])), slots={"qwen": 2}.get)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models={"plan": "opus"})
    fs.ask(f["id"], "What is it about?")
    assert calls[-1][1] == "opus"


def test_ask_the_worker_keeps_the_qa_routing_when_the_card_chose_nothing_for_the_phase(tmp_path):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)
    fs = Features(tmp_path, launch, fake.is_active, route=lambda phase, m="": ("haiku" if phase == "qa" else (m or None), None))
    f = fs.create("Alfa", "One", "x", None, kind="maintenance", phase_models={"build": "opus"})   # not its phase now
    fs.ask(f["id"], "What is it about?")
    assert calls[-1][1] == "haiku"


def test_ask_the_worker_refuses_when_no_profile_is_up(tmp_path):
    from features import FeatureError
    fs, fake, calls = _world(tmp_path, {"qwen": (False, ["qwen"])})
    f = fs.create("Alfa", "One", "x", None, kind="maintenance")
    fs2 = Features(tmp_path, fs._launch, fake.is_active, route=lambda phase, m="": ("qwen", None),
                   resolve=lambda m: {"qwen": (False, ["qwen"])}.get(m, (m, [])))
    n = len(calls)
    with pytest.raises(FeatureError, match="unavailable"):
        fs2.ask(f["id"], "What is it about?")
    assert len(calls) == n


# ---------------------------------------------------------------- the same walk for a screen: only what the cache knows
def _chain(set_, s):
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "qwen-laptop"},
          "qwen-laptop": {"settings": s, "health": "http://laptop:8080/v1/models", "fallback": "sonnet"}, "always": {"settings": s}})


def test_profile_cached_has_three_answers_and_never_probes(profiles, monkeypatch):
    set_, s = profiles
    _chain(set_, s)
    monkeypatch.setattr(chief, "_probe", lambda *a, **k: pytest.fail("probed"))
    now = time.time()
    assert chief.profile_cached("always") is True and chief.profile_cached("qwen") is None
    chief._HEALTH[HEALTH] = (now, False)
    assert chief.profile_cached("qwen") is False
    chief._HEALTH[HEALTH] = (now, True)
    assert chief.profile_cached("qwen") is True
    chief._HEALTH[HEALTH] = (now - chief.HEALTH_TTL_S - 1, True)
    assert chief.profile_cached("qwen") is None                       # too old to be trusted


def test_walk_chain_stops_at_the_first_server_nobody_has_asked(profiles):
    set_, s = profiles
    _chain(set_, s)
    assert chief.walk_chain("qwen", {}, {"qwen": False}.get) == (None, ["qwen"], "qwen-laptop")
    assert chief.walk_chain("qwen", {}, {"qwen": False, "qwen-laptop": True}.get) == ("qwen-laptop", ["qwen"], "")
    assert chief.walk_chain("qwen", {}, lambda n: False) == ("sonnet", ["qwen", "qwen-laptop"], "")
    assert chief.walk_chain("qwen", {"anthropic_fallback": False}, lambda n: False) == (False, ["qwen", "qwen-laptop"], "")
    assert chief.walk_chain("opus", {}, lambda n: pytest.fail("asked")) == ("opus", [], "")


def test_resolve_profile_takes_a_configuration_and_a_source_of_health(profiles):
    set_, s = profiles
    _chain(set_, s)
    assert chief.resolve_profile("qwen", up=lambda n: None) == (None, [])
    assert chief.resolve_profile("qwen", {"anthropic_fallback": False}, lambda n: False) == (False, ["qwen", "qwen-laptop"])
    assert chief.resolve_profile("qwen", {}, lambda n: False) == ("sonnet", ["qwen", "qwen-laptop"])


# ---------------------------------------------------------------- the code behind the yes or no
@pytest.mark.parametrize("code,up", [(200, True), (302, True), (401, True), (404, True), (503, False)])
def test_probe_code_and_up_agree(code, up):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(code)
            self.send_header("Location", "http://127.0.0.1:1/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/"
        assert chief._probe_code(url) == code and chief._probe(url) is up and chief.answer_is_up(code) is up
    finally:
        srv.shutdown()
        srv.server_close()


def test_no_answer_has_no_code():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    assert chief._probe_code(f"http://127.0.0.1:{port}/", 1) is None                  # bound, not listening: refused
    s.listen(1)                                                                       # it takes the connection and never answers
    began = __import__("time").monotonic()
    assert chief._probe_code(f"http://127.0.0.1:{port}/", 0.3) is None and chief._probe(f"http://127.0.0.1:{port}/", 0.3) is False
    assert __import__("time").monotonic() - began < 3 and chief.answer_is_up(None) is False
    s.close()
