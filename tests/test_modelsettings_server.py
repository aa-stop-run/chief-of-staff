"""«Models» in Settings over HTTP, on the demo server (its `qwen` profile is switched off)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_demo_server import DemoServer  # noqa: E402

URL = "/api/settings/models"


@pytest.fixture
def server(tmp_path):
    s = DemoServer(tmp_path)
    yield s
    s.stop()


def config(server) -> Path:
    return next(server.dir.rglob("projects.json"))


def row(server, phase):
    return next(r for r in server.get("/api/settings")[1]["models"]["rows"] if r["phase"] == phase)


def test_the_section_is_in_the_settings_and_a_save_shows_there(server):
    v = server.get("/api/settings")[1]["models"]
    assert "qwen" in v["profiles"] and v["rows"][0]["phase"] == "concept" and v["anthropic_fallback"] is True
    status, r = server.post(URL, {"phase_models": {"review": "qwen", "feature:build": "opus"}, "phase_efforts": {"review": "high"}})
    assert (status, r) == (200, {"saved": True})
    assert (row(server, "review")["model"], row(server, "review")["effort"]) == ("qwen", "high")
    assert json.loads(config(server).read_text(encoding="utf-8"))["phase_models"] == {"review": "qwen", "feature:build": "opus"}


def test_new_request_sees_the_new_default(server):
    def build():
        phases = server.get("/api/phase-models?kind=feature")[1]["phases"]
        return next((p["model"], p["source"]) for p in phases if p["phase"] == "build")
    assert build() == ("", "claude")
    server.post(URL, {"phase_models": {"build": "haiku"}})
    assert build() == ("haiku", "config")
    server.post(URL, {"phase_models": {"build": None}})
    assert build() == ("", "claude")


def test_a_bad_value_is_refused_in_the_users_language_and_nothing_is_written(server):
    before = config(server).read_bytes()
    status, r = server.post(URL, {"phase_models": {"build": "opus", "bild": "opus"}}, headers={"X-Lang": "pt"})
    assert status == 400 and r["error"] == "fase desconhecida: bild"
    status, r = server.post(URL, {"phase_efforts": {"build": "turbo"}})
    assert status == 400 and r["error"] == "unknown effort: turbo"
    assert config(server).read_bytes() == before


def test_without_the_token_nothing_is_saved(server):
    before = config(server).read_bytes()
    assert server.post(URL, {"phase_models": {"build": "opus"}}, token=False)[0] == 403
    assert config(server).read_bytes() == before
