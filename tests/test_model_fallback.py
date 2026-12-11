"""Model profiles with a fallback chain: a phase routed to a profile whose server does not answer runs on the next profile of its
`fallback` chain, or on Anthropic when none answers. A busy profile never makes a phase switch: it waits, as before.

A profile in projects.json: {"qwen": {"settings": "<path>", "max_running": 2, "health": "http://pc:8080/v1/models",
"fallback": "qwen-portatil"}}. `health` is probed with a plain GET (3 s, cached 30 s); any HTTP answer, a 401 included, means up."""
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
from test_model_profiles import _end_build, _to_build  # noqa: E402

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
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "qwen-portatil"},
          "creds": {"settings": s, "health": "http://user:pw@h/", "fallback": 3},
          "ftp": {"settings": s, "health": "ftp://h", "fallback": "bad name; rm"},
          "last": {"settings": s, "fallback": ""}})
    got = chief.model_profiles()
    assert got["qwen"]["health"] == HEALTH and got["qwen"]["fallback"] == "qwen-portatil"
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
    set_({"qwen": {"settings": s, "health": HEALTH, "fallback": "qwen-portatil"},
          "qwen-portatil": {"settings": s, "health": HEALTH, "fallback": ""}})
    _ups(monkeypatch, {"qwen": True})
    assert chief.resolve_profile("qwen") == ("qwen", [])
    _ups(monkeypatch, {"qwen": False, "qwen-portatil": True})
    assert chief.resolve_profile("qwen") == ("qwen-portatil", ["qwen"])
    _ups(monkeypatch, {"qwen": False, "qwen-portatil": False})
    assert chief.resolve_profile("qwen") == ("", ["qwen", "qwen-portatil"])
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
