"""`worker_settings`: what the project workers load when they start, without touching permissions, hooks or model profiles."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chief  # noqa: E402

LEAN = {"claudeMdExcludes": ["**/rules/README.md"], "enabledPlugins": {"a@b": False}, "syncClaudeAiSkills": False, "disableBundledSkills": True}
P = {"name": "Alfa", "slug": "alfa", "path": "/tmp/alfa", "hub": "", "domain": ""}


def settings_of(**kw):
    cmd = chief.build_command(P, "do it", **kw)[1]
    return [cmd[i + 1] for i, x in enumerate(cmd) if x == "--settings"]


def guarded(**kw):
    """Does the worker start with the test-slot guard? It is a plugin, so it needs no --settings."""
    cmd = chief.build_command(P, "do it", **kw)[1]
    return str(chief.STATE / "testslot-plugin") in [cmd[i + 1] for i, x in enumerate(cmd) if x == "--plugin-dir"]


@pytest.fixture
def lean(monkeypatch):
    monkeypatch.setitem(chief.CFG, "worker_settings", LEAN)


def test_a_worker_gets_them_together_with_the_test_guard(lean):
    [text] = settings_of()
    assert json.loads(text) == LEAN and guarded()


def test_a_phase_with_its_own_commands_gets_them_without_the_guard(lean):
    [text] = settings_of(allow=["Bash(git push:*)"])
    assert json.loads(text) == LEAN and not guarded(allow=["Bash(git push:*)"])


def test_a_model_profile_keeps_its_only_settings_file(lean, monkeypatch, tmp_path):
    own = str(tmp_path / "local.json")
    monkeypatch.setitem(chief.CFG, "model_profiles", {"local": {"settings": own}})
    assert settings_of(model="local") == [own]


def test_nothing_configured_changes_nothing(monkeypatch):
    monkeypatch.delitem(chief.CFG, "worker_settings", raising=False)
    assert settings_of() == [] and guarded() and settings_of(allow=["Bash(git push:*)"]) == []
    assert chief.worker_settings_problems() == []


@pytest.mark.parametrize("bad", [{"permissions": {"allow": ["Bash"]}}, {"hooks": {}}, {"env": {"A": "b"}}, {"enabledPlugins": True}, {"disableBundledSkills": "yes"}])
def test_permissions_hooks_and_wrong_types_never_reach_the_worker(monkeypatch, bad):
    monkeypatch.setitem(chief.CFG, "worker_settings", {**bad, "syncClaudeAiSkills": False})
    assert chief.worker_settings() == {"syncClaudeAiSkills": False} and chief.worker_settings_problems() == list(bad)
    assert json.loads(settings_of()[0]) == {"syncClaudeAiSkills": False} and guarded()


def test_something_that_is_not_an_object_is_named_by_doctor(monkeypatch):
    monkeypatch.setitem(chief.CFG, "worker_settings", ["x"])
    assert chief.worker_settings() == {} and chief.worker_settings_problems() == ["worker_settings"]
    assert any("worker_settings" in str(c) for c in chief.doctor_checks())
