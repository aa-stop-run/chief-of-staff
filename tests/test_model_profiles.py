"""Model profiles: a model the Chief reaches through another endpoint (e.g. a local Qwen behind LiteLLM), chosen like any model.

A profile is `model_profiles` in projects.json: {"qwen": {"settings": "<path>", "local": true, "max_running": 1}}. Its worker is
started with `claude --settings <path>` instead of `--model`, the Chief never reads that file, at most `max_running` of its workers
run at once (the others wait), and a `local` profile costs nothing (its tokens are still counted)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
import profiles as generated  # noqa: E402  (`profiles` is the fixture)
import usage  # noqa: E402
from features import WORKING, Features  # noqa: E402
from test_auto_review import REVIEW_OK, Fake, finish_stage  # noqa: E402

P = {"slug": "a", "name": "A", "path": ".", "hub": ""}


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    settings = tmp_path / "qwen.settings.json"
    settings.write_text("{}", encoding="utf-8")

    def set_(value=None, models=None, phase_models=None):
        monkeypatch.setitem(chief.CFG, "model_profiles", value if value is not None else
                            {"qwen": {"settings": str(settings), "local": True, "max_running": 1}})
        monkeypatch.setitem(chief.CFG, "models", models or ["opus", "sonnet"])
        monkeypatch.setitem(chief.CFG, "phase_models", phase_models or {})
        monkeypatch.setitem(chief.CFG, "phase_efforts", {})
    set_()
    return set_, settings


# ---------------------------------------------------------------- configuration
def test_profiles_are_validated_and_invalid_entries_dropped(profiles):
    set_, settings = profiles
    set_({"qwen": {"settings": str(settings), "local": True, "max_running": 1}, "bad name; rm": {"settings": "x"},
          "nosettings": {"local": True}, "list": ["x"], "big": {"settings": str(settings), "max_running": 0},
          "relative": {"settings": "qwen.json"}, "opus": {"settings": str(settings)}})
    got = chief.model_profiles()
    assert set(got) == {"qwen", "big"}                       # a relative path and a real model's name are refused
    assert got["qwen"] == {"settings": str(settings), "local": True, "max_running": 1}
    assert got["big"] == {"settings": str(settings), "local": False, "max_running": None}       # 0 or junk: no limit


def test_a_home_relative_path_is_expanded_once_for_the_check_and_the_launch(profiles, monkeypatch, tmp_path):
    set_, _ = profiles
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    set_({"qwen": {"settings": "~/qwen.settings.json"}})
    _, cmd, _ = chief.build_command(P, "task", None, "qwen", (), "x")
    assert cmd[cmd.index("--settings") + 1] == str(tmp_path / "qwen.settings.json")


def test_a_kind_specific_empty_entry_follows_the_request(profiles):
    set_, _ = profiles
    set_(phase_models={"build": "qwen", "ship:build": ""})
    assert chief.route("build", "sonnet", kind="ship") == ("sonnet", None)
    assert chief.route("build", "", kind="ship") == (None, None)
    assert chief.route("build", "", kind="feature") == ("qwen", None)


def test_malformed_section_means_no_profiles(monkeypatch):
    monkeypatch.setitem(chief.CFG, "model_profiles", ["qwen"])
    assert chief.model_profiles() == {} and chief.profile_slots("qwen") is None


def test_profiles_appear_in_the_model_menu_once(profiles):
    set_, _ = profiles
    assert chief.models() == ["opus", "sonnet", "qwen"]
    set_(models=["qwen", "opus"])
    assert chief.models() == ["qwen", "opus"]


def test_profile_slots(profiles):
    assert chief.profile_slots("qwen") == 1
    assert chief.profile_slots("opus") is None and chief.profile_slots(None) is None


# ---------------------------------------------------------------- the command line
def test_a_profile_launches_with_its_settings_file_and_no_model_flag(profiles):
    _, settings = profiles
    _, cmd, _ = chief.build_command(P, "task", None, "qwen", (), "x")
    assert cmd[cmd.index("--settings") + 1] == str(settings) and "--model" not in cmd
    assert cmd.index("--settings") < cmd.index("--")                      # never after the prompt separator


def values(cmd, flag):
    opts = cmd[:cmd.index("--")]
    return [opts[i + 1] for i, c in enumerate(opts) if c == flag]


def both_plugins():
    return [str(chief.STATE / "worker-plugin"), str(chief.STATE / "testslot-plugin")]


def rules(cmd, flag):
    found = [c.split("=", 1)[1].split(",") for c in cmd[:cmd.index("--")] if c.startswith(flag + "=")]
    return found[0] if found else None


@pytest.mark.parametrize("kind", ["hand", "generated"])
def test_a_profile_worker_does_not_use_the_auto_mode(profiles, kind):
    """Its actions cannot be checked by the auto mode (from 2027-02-16 Claude Code refuses them): it may run commands, and the risk hook
    asks about the dangerous ones. A second `--settings` makes Claude Code drop the profile's endpoint and run on the Anthropic login
    (seen on the server, 2026-12-11: every «qwen» worker ran on Opus), so both hooks travel in plugins and the profile's file stays the only one."""
    set_, settings = profiles
    if kind == "generated":
        settings = generated.path_of("qwen")
        set_({"qwen": {"settings": str(settings), "api": {"base_url": "http://pc:4000", "model": "m", "small_model": "", "context": 131072, "key_command": ""}}})
        assert generated.rules.is_generated("qwen", chief.CFG["model_profiles"]["qwen"], chief.HOME)
    _, cmd, _ = chief.build_command(P, "task", None, "qwen", (), "x")
    assert values(cmd, "--permission-mode") == ["acceptEdits"] and "--model" not in cmd
    assert values(cmd, "--settings") == [str(settings)] and values(cmd, "--plugin-dir") == [*both_plugins(), str(chief.STATE / "profile-plugin")]
    assert "--allowedTools=Bash,WebFetch,WebSearch" in cmd
    deny = rules(cmd, "--disallowedTools")
    assert {"Read(//**/.env)", "Read(~/.ssh/**)", chief.profile_file_rule(settings), chief.NO_PUSH, *chief.FIXED_DENY} <= set(deny)


def test_every_profiles_file_is_denied_not_only_its_own(profiles):
    set_, settings = profiles
    set_({"qwen": {"settings": str(settings)}, "other": {"settings": str(settings.parent / "other.json")}})
    deny = rules(chief.build_command(P, "task", None, "qwen", (), "x")[1], "--disallowedTools")
    assert {chief.profile_file_rule(settings), chief.profile_file_rule(settings.parent / "other.json")} <= set(deny)


@pytest.mark.parametrize("model", ["opus", None])
def test_a_worker_without_a_profile_starts_exactly_as_before(profiles, monkeypatch, model):
    monkeypatch.setattr(chief, "vault_enabled", lambda: False)
    for mode in ((), ("auto",)):
        _, cmd, prompt = chief.build_command(P, "task", *mode, model=model, label="x")
        assert cmd == ["claude", "--bg", "-n", "x", "--permission-mode", "auto", "--plugin-dir", both_plugins()[0], "--plugin-dir", both_plugins()[1],
                       *(["--model", model] if model else []), "--disallowedTools=" + ",".join([*chief.FIXED_DENY, chief.NO_PUSH]), "--", prompt]


@pytest.mark.parametrize("mode", ["auto", "acceptEdits"])
def test_a_mode_chosen_by_hand_is_respected(profiles, mode):
    _, cmd, _ = chief.build_command(P, "task", mode, "qwen", (), "x")
    assert values(cmd, "--permission-mode") == [mode] and values(cmd, "--plugin-dir") == both_plugins()
    assert rules(cmd, "--allowedTools") is None and "Read(//**/.env)" in rules(cmd, "--disallowedTools")


@pytest.mark.parametrize("allow", [(), ("Bash(git commit:*)",)])
@pytest.mark.parametrize("step", ["ship:build", "ship:review", "release:review", "document:build"])
def test_steps_with_their_own_commands_get_no_list(profiles, step, allow):
    """Publishing and promoting run only what they were given, even when `phase_tools` switched their rules off."""
    _, cmd, _ = chief.build_command(P, "task", None, "qwen", (), "x", allow=allow, step=step)
    assert values(cmd, "--permission-mode") == ["acceptEdits"] and rules(cmd, "--allowedTools") == (list(allow) or None)
    assert values(cmd, "--plugin-dir") == (both_plugins()[:1] if allow else both_plugins())
    assert "Read(~/.ssh/**)" in rules(cmd, "--disallowedTools")


def test_a_phase_with_its_own_rules_keeps_only_those(profiles):
    _, cmd, _ = chief.build_command(P, "task", None, "qwen", (), "x", allow=["Bash(make:*)"], step="feature:build")
    assert rules(cmd, "--allowedTools") == ["Bash(make:*)"] and values(cmd, "--plugin-dir") == both_plugins()[:1]


def test_the_profile_rules_are_not_cut_by_the_cap(profiles):
    own = [f"Tool{i}" for i in range(chief.MAX_TOOL_RULES)]
    deny = rules(chief.build_command(P, "task", None, "qwen", (), "x", deny=own)[1], "--disallowedTools")
    assert set(own) | {"Read(//**/.env)", "Read(~/.ssh/**)", chief.profile_file_rule(profiles[1])} <= set(deny)


@pytest.mark.parametrize("path,rule", [("/u/q.json", "Read(//u/q.json)"), ("C:/u/q.json", "Read(//c/u/q.json)"), ("C:\\u\\q.json", "Read(//c/u/q.json)"),
                                       ("/u/my file.json", "Read(//u/my file.json)"), ("/a,b.json", None), ("/a[1].json", None), ("/a*.json", None),
                                       ("/a(1).json", None), ("/a\nb", None), ("/" + "x" * 300, None)])
def test_a_path_that_cannot_be_a_rule(path, rule):
    assert chief.profile_file_rule(path) == rule


@pytest.mark.parametrize("model", ["opus", None])
def test_a_worker_without_a_profile_is_guarded_and_gets_no_settings_flag(profiles, model):
    _, cmd, _ = chief.build_command(P, "task", "auto", model, (), "x")
    assert values(cmd, "--settings") == [] and values(cmd, "--plugin-dir") == both_plugins()
    assert values(cmd, "--model") == ([model] if model else [])


def test_launch_refuses_a_profile_whose_settings_file_is_missing(profiles, monkeypatch, tmp_path):
    set_, _ = profiles
    set_({"qwen": {"settings": str(tmp_path / "missing.json")}})
    monkeypatch.setattr(chief, "lookup", lambda *_: P)
    monkeypatch.setattr(chief, "load_projects", lambda: [P])
    ran = []
    monkeypatch.setattr(chief.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(RuntimeError, match="settings file"):
        chief.launch_worker("A", "task", "qwen")
    assert ran == []


def test_a_launched_profile_worker_is_recorded_with_its_profile(profiles, monkeypatch):
    monkeypatch.setattr(chief, "lookup", lambda *_: P)
    monkeypatch.setattr(chief, "load_projects", lambda: [P])
    monkeypatch.setattr(chief, "load_workers", lambda: [])
    recorded = []
    monkeypatch.setattr(chief, "record_worker", recorded.append)

    class R:
        stdout, stderr = "backgrounded · abcdef12", ""
    monkeypatch.setattr(chief.subprocess, "run", lambda *a, **k: R())
    w = chief.launch_worker("A", "task", "qwen")
    assert w["profile"] == "qwen" and w["model"] == "qwen" and recorded[0]["profile"] == "qwen"
    w = chief.launch_worker("A", "task", "opus")
    assert "profile" not in w


@pytest.mark.parametrize("allow", [[], ["Bash(make:*)"]])
def test_the_record_keeps_only_the_phases_own_rules(profiles, monkeypatch, allow):
    monkeypatch.setattr(chief, "lookup", lambda *_: P)
    monkeypatch.setattr(chief, "load_projects", lambda: [P])
    monkeypatch.setattr(chief, "record_worker", lambda w: None)
    monkeypatch.setattr(chief.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "backgrounded · abcdef12", "stderr": ""})())
    assert chief.launch_worker("A", "task", "qwen", allow=allow).get("allowed_tools", []) == allow


@pytest.mark.parametrize("extra,mode", [([], "acceptEdits"), (["--mode", "auto"], "auto")])
def test_dispatch_shows_the_mode(profiles, monkeypatch, capsys, extra, mode):
    monkeypatch.setattr(chief, "find", lambda *_: P)
    monkeypatch.setattr(sys, "argv", ["chief.py", "dispatch", "A", "--task", "x", "--model", "qwen", "--dry-run", *extra])
    chief.main()
    assert f"--permission-mode {mode} " in capsys.readouterr().out


# ---------------------------------------------------------------- routing per kind and phase
def test_a_kind_specific_phase_wins_over_the_plain_phase(profiles):
    set_, _ = profiles
    set_(phase_models={"feature:build": "qwen", "fix:build": "qwen", "review": "opus"})
    assert chief.route("build", "", kind="feature") == ("qwen", None)
    assert chief.route("build", "sonnet", kind="ship") == ("sonnet", None)       # the commit phase of «ship» is not an implementation
    assert chief.route("build", "") == (None, None)
    assert chief.route("review", "", kind="feature") == ("opus", None)
    assert chief.route_step({"id": "build", "phase": "build"}, "", kind="fix") == ("qwen", None)
    assert chief.route_step({"id": "build", "phase": "build"}, "", kind="release") == (None, None)


# ---------------------------------------------------------------- one Qwen worker at a time
def _world(tmp_path):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)

    route_step = lambda step, m="", kind="": ("qwen" if step.get("phase") == "build" else (m or None), None)  # noqa: E731
    fs = Features(tmp_path, launch, fake.is_active, auto_review=True, route_step=route_step,
                  slots=lambda model: 1 if model == "qwen" else None)
    return fs, fake, calls


def _end_build(fake, root, f):
    """The build worker of `f` stops with its report written (Fake.finish would stop the last worker launched instead)."""
    fake.active.discard(f["worker_id"])
    (Path(root) / "features" / f["id"] / "report.md").write_text("# report", encoding="utf-8")


def _to_build(fs, fake, root, title):
    f = fs.create("Alfa", title, "x", None, kind="maintenance")
    finish_stage(fs, fake, root, f["id"], "plan.md")
    finish_stage(fs, fake, root, f["id"], "plan-review.md", REVIEW_OK)
    fs.approve(f["id"])
    return next(x for x in fs.list() if x["id"] == f["id"])


def test_a_second_build_on_the_profile_waits_and_starts_when_the_first_ends(tmp_path):
    fs, fake, calls = _world(tmp_path)
    a = _to_build(fs, fake, tmp_path, "One")
    assert a["status"] == WORKING and a["profile"] == "qwen" and calls[-1][1] == "qwen"
    b = _to_build(fs, fake, tmp_path, "Two")
    assert not any(label == "two-build" for label, _ in calls)                      # its plan ran; its build did not start
    assert b["status"] == WORKING and b["queued"]["model"] == "qwen"
    assert any(h["event"] == "waiting for qwen" for h in b["history"])
    fs.list()
    assert next(x for x in fs.list() if x["id"] == b["id"])["status"] == WORKING        # waiting is not a failure
    assert fs.start_queued() == []                                                    # the first still runs
    _end_build(fake, tmp_path, a)                            # first build ends; its review is Claude's
    fs.list()
    assert fs.start_queued() == [b["id"]]
    b = next(x for x in fs.list() if x["id"] == b["id"])
    assert "queued" not in b and b["profile"] == "qwen" and calls[-1] == ("two-build", "qwen")


def test_a_phase_queues_behind_requests_already_waiting_for_the_same_model(tmp_path):
    """First come, first served: a request whose phase ended does not take the slot it freed for its next phase while others
    wait for the same model (seen on the server: two busy requests kept the two Qwen slots and the queue never moved)."""
    from test_auto_review import REVIEW_BLOCKED
    fs, fake, calls = _world(tmp_path)
    a = _to_build(fs, fake, tmp_path, "One")                       # holds qwen's only slot
    b = _to_build(fs, fake, tmp_path, "Two")                       # waits for it
    _end_build(fake, tmp_path, a)
    a = next(x for x in fs.list() if x["id"] == a["id"])          # its review runs off the profile
    assert a["stage"] == "review"
    fake.active.discard(a["worker_id"])
    (Path(tmp_path) / "features" / a["id"] / "review.md").write_text(REVIEW_BLOCKED, encoding="utf-8")
    a = next(x for x in fs.list() if x["id"] == a["id"])          # the fix round would go back to qwen...
    assert a["stage"] == "build" and a["queued"]["model"] == "qwen"   # ...but b was there first
    assert fs.start_queued() == [b["id"]]
    assert next(x for x in fs.list() if x["id"] == a["id"]).get("queued")


def test_a_waiting_phase_ends_its_previous_session_and_names_no_worker(tmp_path):
    stopped, fake = [], Fake()
    route_step = lambda step, m="", kind="": ("qwen" if step.get("phase") == "build" else (m or None), None)  # noqa: E731
    fs = Features(tmp_path, fake.launch, fake.is_active, auto_review=True, route_step=route_step,
                  slots=lambda model: 1 if model == "qwen" else None, on_release=stopped.append)
    _to_build(fs, fake, tmp_path, "One")
    b = _to_build(fs, fake, tmp_path, "Two")
    assert b["queued"] and b["worker_id"] == "" and b["worker_name"] == ""
    assert stopped and stopped[-1].startswith("w")              # its plan validator's session was ended, not left idle


def test_phases_off_the_profile_are_never_held(tmp_path):
    fs, fake, calls = _world(tmp_path)
    _to_build(fs, fake, tmp_path, "One")
    f = fs.create("Alfa", "Other", "x", None, kind="maintenance")           # its plan runs on Claude: no waiting
    assert calls[-1][1] is None and "queued" not in next(x for x in fs.list() if x["id"] == f["id"])


def test_a_waiting_request_can_be_cancelled_and_never_starts(tmp_path):
    fs, fake, calls = _world(tmp_path)
    a = _to_build(fs, fake, tmp_path, "One")
    b = _to_build(fs, fake, tmp_path, "Two")
    fs.cancel(b["id"])
    _end_build(fake, tmp_path, a)
    fs.list()
    n = len(calls)
    assert fs.start_queued() == [] and len(calls) == n
    assert "queued" not in next(x for x in fs.list() if x["id"] == b["id"])


def test_a_waiting_phase_moved_to_another_model_leaves_the_queue_and_starts(tmp_path):
    """Seen on the server: the user switched a phase waiting for qwen to opus on its card and it kept waiting for qwen."""
    fs, fake, calls = _world(tmp_path)
    _to_build(fs, fake, tmp_path, "One")                                 # holds qwen's only slot
    b = _to_build(fs, fake, tmp_path, "Two")
    assert b["queued"]["model"] == "qwen"
    fs.set_phase_models(b["id"], {"build": "opus"})
    assert fs.start_queued() == [b["id"]]
    b = next(x for x in fs.list() if x["id"] == b["id"])
    assert "queued" not in b and calls[-1] == ("two-build", "opus") and not b.get("profile")


def test_a_waiting_phase_routed_to_claude_codes_default_starts_on_it(tmp_path):
    fs, fake, calls = _world(tmp_path)
    _to_build(fs, fake, tmp_path, "One")
    b = _to_build(fs, fake, tmp_path, "Two")
    fs._route_step = lambda step, m="", kind="": (None, None)            # the configuration no longer sends builds to qwen
    assert fs.start_queued() == [b["id"]] and calls[-1] == ("two-build", None)


def test_a_waiting_phase_moved_to_another_busy_profile_waits_for_that_one(tmp_path):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)

    route_step = lambda step, m="", kind="": ("qwen" if step.get("phase") == "build" else (m or None), None)  # noqa: E731
    fs = Features(tmp_path, launch, fake.is_active, auto_review=True, route_step=route_step,
                  slots=lambda model: 1 if model in ("qwen", "qwen-laptop") else None)
    _to_build(fs, fake, tmp_path, "One")                                 # holds qwen
    c = fs.create("Alfa", "Three", "x", None, kind="maintenance", phase_models={"plan": "qwen-laptop"})   # holds qwen-laptop
    b = _to_build(fs, fake, tmp_path, "Two")
    fs.set_phase_models(b["id"], {"build": "qwen-laptop"})
    assert fs.start_queued() == []
    b = next(x for x in fs.list() if x["id"] == b["id"])
    assert b["queued"]["model"] == "qwen-laptop" and any(h["event"] == "waiting for qwen-laptop" for h in b["history"])
    assert c["status"] == WORKING


def test_without_slots_nothing_ever_waits(tmp_path):
    calls, fake = [], Fake()
    fs = Features(tmp_path, fake.launch, fake.is_active, route_step=lambda step, m="", kind="": ("qwen", None))
    a = _to_build(fs, fake, tmp_path, "One")
    b = _to_build(fs, fake, tmp_path, "Two")
    assert "queued" not in a and "queued" not in b and "profile" not in b


# ---------------------------------------------------------------- cost
def _line(model, inp, out):
    return json.dumps({"type": "assistant", "timestamp": "2026-12-09T10:00:00Z", "requestId": "r1",
                       "message": {"id": "m1", "model": model, "role": "assistant",
                                   "usage": {"input_tokens": inp, "output_tokens": out}}})


def test_a_local_profile_worker_is_filed_under_its_profile_and_costs_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    log = tmp_path / "claude" / "projects" / "p" / "aaaa1111-0000-0000-0000-000000000000.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(_line("claude-opus-5-5", 1000, 500) + "\n", encoding="utf-8")      # the gateway's alias looks like Opus
    ledger = usage.Ledger(tmp_path / "usage.json")
    w = {"id": "aaaa1111", "project": "A", "cwd": "", "profile": "qwen"}
    ledger.refresh([w], None, {"qwen": {"local": True}})
    row = ledger.load()["aaaa1111"]["models"]
    assert list(row) == ["qwen"] and row["qwen"]["cost_usd"] == 0 and row["qwen"]["unpriced_messages"] == 0
    assert row["qwen"]["input"] == 1000 and row["qwen"]["output"] == 500


def test_a_paid_profile_is_unpriced_unless_prices_name_it(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    log = tmp_path / "claude" / "projects" / "p" / "bbbb2222-0000-0000-0000-000000000000.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(_line("claude-opus-5-5", 1000, 0) + "\n", encoding="utf-8")
    ledger = usage.Ledger(tmp_path / "usage.json")
    w = {"id": "bbbb2222", "project": "A", "cwd": "", "profile": "gw"}
    ledger.refresh([w], None, {"gw": {"local": False}})
    assert ledger.load()["bbbb2222"]["models"]["gw"]["unpriced_messages"] == 1
    one = {"input": 1, "output": 0, "cache_write_5m": 0, "cache_write_1h": 0, "cache_read": 0}
    ledger.refresh([w], {"gw": one}, {"gw": {"local": False}})
    assert ledger.load()["bbbb2222"]["models"]["gw"]["cost_usd"] == pytest.approx(0.001)


def test_the_ticker_saves_what_its_refresh_advanced(tmp_path):
    fs, fake, calls = _world(tmp_path)
    a = _to_build(fs, fake, tmp_path, "One")
    _to_build(fs, fake, tmp_path, "Two")                                  # waits
    _end_build(fake, tmp_path, a)
    fs.start_queued()                                                     # its refresh launches One's review: it must be kept
    n = len(calls)
    fs.list()
    assert len(calls) == n                                                # no second reviewer from a state that was never saved
    assert sum(1 for label, _ in calls if label == "one-review") == 1


def test_a_later_phase_off_the_profile_frees_the_slot_whatever_path_starts_it(tmp_path):
    calls, fake = [], Fake()

    def launch(project, task, model, extra_dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, extra_dirs, label=label)

    route_step = lambda step, m="", kind="": ("qwen" if step.get("phase") == "plan" else None, None)  # noqa: E731
    fs = Features(tmp_path, launch, fake.is_active, auto_review=True, route_step=route_step,
                  slots=lambda model: 1 if model == "qwen" else None)
    f = fs.create("Alfa", "One", "x", None, kind="maintenance")
    assert next(x for x in fs.list() if x["id"] == f["id"])["profile"] == "qwen"
    finish_stage(fs, fake, tmp_path, f["id"], "plan.md")                  # its validator (another start path) runs on Claude
    assert "profile" not in next(x for x in fs.list() if x["id"] == f["id"])


def test_feedback_survives_a_wait_that_ends_in_a_failure(tmp_path):
    fs, fake, calls = _world(tmp_path)
    _to_build(fs, fake, tmp_path, "One")
    b = _to_build(fs, fake, tmp_path, "Two")
    assert b["feedback"]["stage"] == "build"


def test_switching_local_off_reprices_what_was_measured(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    log = tmp_path / "claude" / "projects" / "p" / "cccc3333-0000-0000-0000-000000000000.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(_line("claude-opus-5-5", 1000, 0) + "\n", encoding="utf-8")
    ledger = usage.Ledger(tmp_path / "usage.json")
    w = {"id": "cccc3333", "project": "A", "cwd": "", "profile": "qwen"}
    ledger.refresh([w], None, {"qwen": {"local": True}})
    assert ledger.refresh([w], None, {"qwen": {"local": False}}) == 1
    assert ledger.load()["cccc3333"]["models"]["qwen"]["unpriced_messages"] == 1


# ---------------------------------------------------------------- a profile that was removed
def _launch_env(monkeypatch):
    monkeypatch.setattr(chief, "load_projects", lambda: [P])
    ran = []

    class R:
        stdout, stderr = "backgrounded · abcdef12", ""
    monkeypatch.setattr(chief.subprocess, "run", lambda cmd, **k: ran.append(cmd) or R())
    return ran


def test_a_removed_profile_never_launches(profiles, monkeypatch, tmp_path):
    """`claude --model <name>` would go to Anthropic: a closed request that names it, a dispatch and the vault check are refused."""
    from features import FeatureError
    from i18n import translate
    set_, settings = profiles
    set_({}, phase_models={"sanitize": "qwen"})
    monkeypatch.setitem(chief.CFG, "removed_profiles", ["qwen", "Org/Old"])
    ran = _launch_env(monkeypatch)
    fake = Fake()
    fs = Features(tmp_path / "state", lambda project, task, model, extra, label=None, **kw: chief.launch_worker(project, task, model, extra, label=label),
                  fake.is_active, route=chief.route, resolve=chief.resolve_profile, slots=chief.profile_slots)
    chief.STATE.mkdir(parents=True, exist_ok=True)
    f = fs.create("A", "T", "x", "opus")
    ran.clear()
    all_ = fs._load()
    all_[0].update(status="done", phase_models={all_[0]["stage"]: "qwen"})
    fs._save(all_)
    with pytest.raises(FeatureError) as e:
        fs.ask(f["id"], "why?")
    assert "«qwen» was removed" in str(e.value) and "add it again" in str(e.value)
    pt = translate(str(e.value), "pt")
    assert "«qwen» foi removido" in pt and "removed" not in pt and pt.startswith("não consegui lançar o worker")
    with pytest.raises(RuntimeError, match="model_profiles"):                  # a name the form does not take: only by hand
        chief.launch_worker("A", "task", "Org/Old")
    with pytest.raises(RuntimeError, match="was removed"):
        chief.launch_sanitizer("x", tmp_path / "a" / "b")
    assert ran == []


def test_a_removed_name_written_again_by_hand_works(profiles, monkeypatch):
    monkeypatch.setitem(chief.CFG, "removed_profiles", ["qwen", "opus"])
    ran = _launch_env(monkeypatch)
    chief.STATE.mkdir(parents=True, exist_ok=True)
    chief.launch_worker("A", "task", "qwen")
    chief.launch_worker("A", "task", "opus")                                    # a real model is never blocked
    monkeypatch.setitem(chief.CFG, "removed_profiles", [None, "qwen"])
    chief.launch_worker("A", "task", None)                                      # nor Claude Code's default, whatever the list has
    assert len(ran) == 3
