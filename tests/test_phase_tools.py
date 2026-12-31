"""Permission rules per phase (`phase_tools` in projects.json): narrow git/gh rules for the «ship» phases, nothing for any other phase."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
from features import Features  # noqa: E402
from test_auto_review import Fake, finish_stage  # noqa: E402

P = {"slug": "a", "name": "Alfa", "path": ".", "hub": ""}


@pytest.fixture
def cfg(monkeypatch):
    def set_(value):
        monkeypatch.setitem(chief.CFG, "phase_tools", value)
    set_({})
    return set_


def test_only_the_publication_phase_may_push_and_open_a_pr(cfg):
    allow, deny = chief.tools_for("ship", "review")
    assert "Bash(git push -u:*)" in allow and "Bash(gh pr create:*)" in allow
    assert not any("push" in a for a in chief.tools_for("ship", "build")[0])
    assert "Bash(git push:*)" in chief.tools_for("ship", "build")[1]                # the commit phase can never push
    assert any("--force" in d for d in deny) and any("gh pr merge" in d for d in deny) and any("gh auth" in d for d in deny)


@pytest.mark.parametrize("kind,stage", [("feature", "build"), ("feature", "review"), ("fix", "build"), ("analysis", "review"),
                                        ("maintenance", "build"), ("ship", "qa"), ("release", "review"), ("feature", "plan-validation")])
def test_every_other_phase_gets_no_extra_permissions(cfg, kind, stage):
    assert chief.tools_for(kind, stage) == ([], [])


def test_the_configuration_replaces_an_entry_and_can_switch_it_off(cfg):
    cfg({"ship:review": {"allow": ["Bash(git push -u:*)"], "deny": []}, "release:review": {"allow": ["Bash(./deploy.sh:*)"]}, "ship:build": {}})
    assert chief.tools_for("ship", "review") == (["Bash(git push -u:*)"], [])
    assert chief.tools_for("release", "review") == (["Bash(./deploy.sh:*)"], [])
    assert chief.tools_for("ship", "build") == ([], [])                              # an empty entry switches the default off


def test_invalid_rules_are_dropped_and_the_list_is_capped(cfg):
    cfg({"ship:review": {"allow": ["Bash(git push -u:*)", "rm -rf /", "Bash(a,b)", "", 7, "Bash(" + "x" * 300 + ")"] + [f"Tool{i}" for i in range(40)]}})
    allow, _ = chief.tools_for("ship", "review")
    assert allow[0] == "Bash(git push -u:*)" and "rm -rf /" not in allow and "Bash(a,b)" not in allow and len(allow) == chief.MAX_TOOL_RULES
    cfg("everything")
    assert chief.tools_for("ship", "review") == (chief.tools_for("ship", "review")[0], chief.tools_for("ship", "review")[1])
    cfg({"ship:review": "yes"})
    assert chief.tools_for("ship", "review")[0] == chief.DEFAULT_PHASE_TOOLS["ship:review"]["allow"]


def test_the_command_line_keeps_the_prompt_out_of_the_variadic_options():
    _, cmd, prompt = chief.build_command(P, "task", allow=["Bash(git push -u:*)", "Bash(gh pr create:*)"], deny=["Bash(git push*--force*)"])
    deny = next(c for c in cmd if c.startswith("--disallowedTools=")).split("=", 1)[1].split(",")
    assert "--allowedTools=Bash(git push -u:*),Bash(gh pr create:*)" in cmd and deny[0] == "Bash(git push*--force*)"
    assert chief.NO_PUSH not in deny and all(d in deny for d in chief.FIXED_DENY)     # it was allowed one push, nothing more
    assert cmd[-2:] == ["--", prompt] and cmd.index("--") > cmd.index("--permission-mode")
    _, plain, prompt = chief.build_command(P, "task")
    assert plain[-2:] == ["--", prompt] and not any(c.startswith("--allowedTools") for c in plain)
    denied = next(c for c in plain if c.startswith("--disallowedTools=")).split("=", 1)[1].split(",")
    assert chief.NO_PUSH in denied and all(d in denied for d in chief.FIXED_DENY)     # every worker: no push, whatever its phase


def test_features_pass_the_rules_of_the_phase_they_launch(tmp_path):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, kw))
        return fake.launch(project, task, model, extra_dirs, label=label)

    fs = Features(tmp_path, launch, fake.is_active, tools=lambda kind, stage: chief.tools_for(kind, stage))
    f = fs.create("Alfa", "Commit", "Commit the website.", None, kind="ship")
    assert calls[-1][1]["allow"] == chief.tools_for("ship", "build")[0] and "git push" in " ".join(calls[-1][1]["deny"])
    finish_stage(fs, fake, tmp_path, f["id"], "report.md", "## Execution status\nEXECUTED\n\n## Ready to publish\n`git push -u origin feat/x`\n")
    fs.approve(f["id"])
    assert "Bash(git push -u:*)" in calls[-1][1]["allow"]
    g = fs.create("Alfa", "Login", "x", None, kind="feature")
    assert "allow" not in calls[-1][1] and g["stage"] == "spec"


def test_features_without_a_tools_hook_behave_as_before(tmp_path):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None):                         # the old signature: no extra arguments allowed
        calls.append(label)
        return fake.launch(project, task, model, extra_dirs, label=label)

    Features(tmp_path, launch, fake.is_active).create("Alfa", "Commit", "x", None, kind="ship")
    assert len(calls) == 1


# ---------------------------------------------------------------- the step a profile's worker is for
def _on(tmp_path, launch, model="qwen", profiles=("qwen",), **kw):
    """Requests routed to `model`, with a profile that has no limit of workers (so no slots)."""
    fake = Fake()

    def launched(project, task, m, extra_dirs, label=None, **rules):
        launch(m, rules)
        return fake.launch(project, task, m, extra_dirs, label=label)
    return Features(tmp_path, launched, fake.is_active, route=lambda phase, m, **_: (model, None), is_profile=lambda m: m in profiles, **kw)


@pytest.mark.parametrize("model,step", [("qwen", "ship:build"), ("opus", None)])
def test_the_step_goes_with_a_profile_only(tmp_path, model, step):
    calls = []
    _on(tmp_path, lambda *a: calls.append(a), model).create("Alfa", "Commit", "x", None, kind="ship")
    assert calls[0][0] == model and calls[0][1].get("step") == step


def test_a_phase_that_fell_back_to_claude_gets_no_step(tmp_path):
    calls = []
    _on(tmp_path, lambda *a: calls.append(a), resolve=lambda m: ("sonnet", ["qwen"])).create("Alfa", "Commit", "x", None, kind="ship")
    assert calls[0][0] == "sonnet" and "step" not in calls[0][1]


@pytest.mark.parametrize("kind,open_list", [("ship", False), ("feature", True)])
def test_a_publication_on_a_profile_reaches_the_command(tmp_path, monkeypatch, cfg, kind, open_list):
    """From the request to the command, with the publication's own rules switched off in `phase_tools`."""
    cfg({"ship:build": {}})
    settings, ran = tmp_path / "q.json", []
    settings.write_text("{}", encoding="utf-8")
    monkeypatch.setitem(chief.CFG, "model_profiles", {"qwen": {"settings": str(settings)}})
    monkeypatch.setattr(chief, "load_projects", lambda: [P])
    monkeypatch.setattr(chief, "lookup", lambda *_: P)
    monkeypatch.setattr(chief, "record_worker", lambda w: None)
    monkeypatch.setattr(chief.subprocess, "run", lambda cmd, **k: ran.append(cmd) or type("R", (), {"stdout": "backgrounded · abcdef12", "stderr": ""})())
    fs = Features(tmp_path / "state", chief.launch_worker, lambda w: True, route=lambda *a, **k: ("qwen", None), tools=chief.tools_for,
                  is_profile=lambda m: m in chief.model_profiles())
    fs.create("Alfa", "Commit", "x", None, kind=kind)
    (cmd,) = [c for c in ran if "--bg" in c]
    assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits"
    assert ("--allowedTools=Bash,WebFetch,WebSearch" in cmd) is open_list and (str(chief.STATE / "profile-plugin") in cmd) is open_list
