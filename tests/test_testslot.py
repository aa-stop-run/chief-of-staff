"""Test slots (scripts/testslot.py): heavy test runs wait for a free slot and enough memory, and a slot is always released."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chief  # noqa: E402
import testslot  # noqa: E402


@pytest.fixture
def home(tmp_path):
    def make(cfg=None):
        (tmp_path / "projects.json").write_text(json.dumps(cfg or {}), encoding="utf-8")
        return tmp_path
    return make


@pytest.mark.parametrize("cfg,want", [({}, {"slots": 2, "min_free_mb": 3072}),
                                      ({"test_slots": {"slots": 3, "min_free_mb": 0}}, {"slots": 3, "min_free_mb": 0}),
                                      ({"test_slots": {"slots": 0, "min_free_mb": -1}}, {"slots": 2, "min_free_mb": 3072}),
                                      ({"test_slots": {"slots": True, "min_free_mb": "x"}}, {"slots": 2, "min_free_mb": 3072}),
                                      ({"test_slots": "nope"}, {"slots": 2, "min_free_mb": 3072})])
def test_settings(cfg, want):
    assert testslot.settings(cfg) == want


def test_only_as_many_runs_as_slots(home):
    d = testslot.slot_dir(home({"test_slots": {"slots": 2}}))
    a, b = testslot.take_any(d, 2), testslot.take_any(d, 2)
    assert a and b and testslot.take_any(d, 2) is None
    a.release()
    c = testslot.take_any(d, 2)
    assert c is not None
    b.release()
    c.release()


def test_a_run_waits_for_a_busy_slot_and_then_runs(home):
    h = home({"test_slots": {"slots": 1, "min_free_mb": 0}})
    held = testslot.take_any(testslot.slot_dir(h), 1)
    said, sleeps = [], []

    class Out:
        def write(self, s):
            said.append(s)

        def flush(self):
            pass

    def sleep(_s):                       # the other worker's run ends while this one waits
        sleeps.append(1)
        held.release()
    rc = testslot.run(h, [sys.executable, "-c", "import sys; sys.exit(3)"], out=Out(), sleep=sleep)
    assert rc == 3 and sleeps == [1]
    text = "".join(said)
    assert "all 1 test slots are in use" in text and "running" in text
    assert testslot.status(h) == [{"slot": 0, "busy": False}]          # released after the run


def test_low_memory_also_waits(home):
    h = home({"test_slots": {"slots": 2, "min_free_mb": 1000}})
    mem = iter([200, 5000])
    said = []

    class Out:
        def write(self, s):
            said.append(s)

        def flush(self):
            pass
    rc = testslot.run(h, [sys.executable, "-c", "pass"], out=Out(), sleep=lambda s: None, free=lambda: next(mem))
    assert rc == 0 and "only 200 MB of memory free" in "".join(said)


def test_status_shows_the_holder(home):
    h = home({"test_slots": {"slots": 2}})
    s = testslot.take_any(testslot.slot_dir(h), 2)
    s.note({"pid": 1, "cwd": "/w", "command": "pytest", "since": 1.0})
    rows = testslot.status(h)
    assert rows[0]["busy"] and rows[0]["command"] == "pytest" and rows[1] == {"slot": 1, "busy": False}
    s.release()
    assert not testslot.status(h)[0]["busy"]


def test_the_command_line(home, capsys):
    h = home({"test_slots": {"slots": 1, "min_free_mb": 0}})
    assert testslot.main(["--home", str(h), "run", "--", sys.executable, "-c", "import sys; sys.exit(5)"]) == 5
    assert testslot.main(["--home", str(h), "run"]) == 2
    assert testslot.main(["--home", str(h), "status"]) == 0
    assert '"busy": false' in capsys.readouterr().out


# ---------------------------------------------------------------- the guard (a PreToolUse hook on Bash)
@pytest.mark.parametrize("cmd", ["pytest", "python3 -m pytest -q", "cd work && python -m pytest tests", "docker compose up -d --build",
                                 "docker run --rm img pytest", "docker build -t x .", "docker-compose run app", "npm test",
                                 "npm run build", "npx tsc --noEmit", "make test", "bash /home/x/.claude/jobs/a/tmp/suite.sh /w",
                                 "sh run_tests.sh", "uv run pytest -x"])
def test_heavy_commands_are_caught(cmd):
    assert testslot.heavy(cmd)


@pytest.mark.parametrize("cmd", ["git status", "pytest tests/test_a.py -q", "python -m pytest tests/test_a.py::test_x",
                                 "pytest --version", "docker ps", "docker compose logs app", "docker compose ps",
                                 "python3 /c/testslot.py run -- bash -c 'cd w && pytest'", "ls tests", "cat pytest.ini",
                                 "grep -rn tsconfig ."])
def test_light_commands_pass(cmd):
    assert testslot.heavy(cmd) == ""


def test_the_guard_answer():
    out = json.loads(testslot.guard(json.dumps({"tool_input": {"command": "pytest"}}), "python ts.py"))
    hs = out["hookSpecificOutput"]
    assert hs["permissionDecision"] == "deny" and "python ts.py run --" in hs["permissionDecisionReason"]
    assert testslot.guard(json.dumps({"tool_input": {"command": "ls"}}), "w") == ""
    assert testslot.guard("not json", "w") == "" and testslot.guard("", "w") == ""        # never blocks on a bad input


# ---------------------------------------------------------------- wired into every worker launch
ALFA = {"name": "Alfa", "path": "/w", "hub": "", "slug": "alfa"}


def plugin_dirs(cmd):
    opts = cmd[:cmd.index("--")]
    return [opts[i + 1] for i, c in enumerate(opts) if c == "--plugin-dir"]


def test_workers_get_the_rule_and_the_guard():
    _, cmd, prompt = chief.build_command(ALFA, "do x", "auto", "opus")
    assert plugin_dirs(cmd) == [str(chief.STATE / "worker-plugin"), str(chief.STATE / "testslot-plugin")]
    assert "7. Heavy test runs" in prompt and "testslot.py" in prompt and "run -- bash -c" in prompt


@pytest.mark.parametrize("model", [None, "opus", "qwen"])
def test_a_phase_with_its_own_commands_is_not_guarded(monkeypatch, model):
    """Publish, promote: they run the commands they were given."""
    monkeypatch.setattr(chief, "model_profiles", lambda: {"qwen": {"settings": "/x/q.json", "local": True, "max_running": 1}})
    _, cmd, _ = chief.build_command(ALFA, "publish", "auto", model, allow=["Bash(git push -u:*)"])
    assert plugin_dirs(cmd) == [str(chief.STATE / "worker-plugin")]


def test_invalid_allow_rules_do_not_switch_the_guard_off():
    _, cmd, _ = chief.build_command(ALFA, "do x", "auto", "opus", allow=["rm -rf /", 7])
    assert str(chief.STATE / "testslot-plugin") in plugin_dirs(cmd)


def test_the_guard_plugin_command_really_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(chief, "HOME", tmp_path / "with space")
    monkeypatch.setattr(chief, "STATE", tmp_path / "with space" / "state")
    d = chief.testslot_plugin()
    assert d == chief.STATE / "testslot-plugin"
    assert json.loads((d / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"] == "chief-testslot"
    hooks = json.loads((d / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["PreToolUse"]
    (entry,) = hooks["PreToolUse"]
    command = entry["hooks"][0]["command"]
    assert entry["matcher"] == "Bash" and command.endswith(" guard")

    def ask(what):
        r = subprocess.run(command, shell=True, input=json.dumps({"tool_input": {"command": what}}), capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()
    assert json.loads(ask("pytest"))["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert ask("ls") == ""


def test_the_guard_plugin_is_written_once_and_repaired():
    d = chief.testslot_plugin()
    files = [d / ".claude-plugin" / "plugin.json", d / "hooks" / "hooks.json"]
    good, stamps = files[1].read_text(encoding="utf-8"), [f.stat().st_mtime_ns for f in files]
    chief.testslot_plugin()
    assert [f.stat().st_mtime_ns for f in files] == stamps
    files[1].write_text("{}", encoding="utf-8")
    chief.testslot_plugin()
    assert files[1].read_text(encoding="utf-8") == good
    files[1].unlink()
    chief.testslot_plugin()
    assert files[1].read_text(encoding="utf-8") == good
