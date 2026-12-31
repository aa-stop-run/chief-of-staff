"""What a worker asks the user (a permission, a question) reaches the dashboard with the exact command, and the answer goes back
through Claude Code's PermissionRequest hook (scripts/workerask.py)."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import chief
import workerask as wa
from alerts import Alerts

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
BASH = {"session_id": "7de46424-daa0-4efc", "hook_event_name": "PermissionRequest", "tool_name": "Bash", "cwd": "/p/w",
        "tool_input": {"command": "docker run -d \\\n  -e JWT_SECRET='hunter2hunter2' app:1", "description": "Start the app"}}
QUESTIONS = [{"question": "Which colour?", "header": "Colour", "multiSelect": False,
              "options": [{"label": "Red", "description": "warm"}, {"label": "Blue", "description": "cold"}]}]
ASK = {**BASH, "tool_name": "AskUserQuestion", "tool_input": {"questions": QUESTIONS}}


def put(folder, event=BASH):
    return wa.submit(folder, event)


def beat(folder, rid, at):
    os.utime(wa.request_file(folder, rid), (at, at))


def test_the_dashboard_sees_the_whole_command_without_its_secrets(tmp_path):
    rid = put(tmp_path)
    (v,) = wa.pending(tmp_path, {"7de46424": "blocked"})
    assert v["id"] == rid and v["worker"] == "7de46424" and v["kind"] == "permission" and v["tool"] == "Bash"
    assert "docker run -d \\\n" in v["what"] and "app:1" in v["what"] and "hunter2" not in json.dumps(v)
    assert v["why"] == "Start the app" and v["hidden"] is True and v["cut"] is False


def test_another_tool_shows_what_it_was_given_and_a_huge_one_says_it_was_cut(tmp_path):
    put(tmp_path, {**BASH, "tool_name": "Write", "tool_input": {"file_path": "/etc/x", "content": "y" * 20000}})
    (v,) = wa.pending(tmp_path, {"7de46424": "blocked"})
    assert "/etc/x" in v["what"] and v["cut"] is True and len(v["what"]) <= wa.MAX_SHOWN


def test_a_question_comes_with_its_options(tmp_path):
    put(tmp_path, ASK)
    (v,) = wa.pending(tmp_path, {"7de46424": "blocked"})
    assert v["kind"] == "question" and v["questions"][0]["options"][1]["label"] == "Blue"


def test_a_request_goes_only_after_its_worker_was_seen_not_waiting_for_a_whole_minute(tmp_path):
    rid, t = put(tmp_path), time.time()

    def look(states, at):
        beat(tmp_path, rid, at)
        return len(wa.pending(tmp_path, states, now=at))
    waiting, busy = {"7de46424": "blocked"}, {"7de46424": "working"}
    assert look(waiting, t + 600) == 1 and look({}, t + 601) == 0                       # one odd reading of an old request changes nothing
    assert look(waiting, t + 605) == 1
    assert look(busy, t + 610) == 0 and look(None, t + 660) == 1                        # claude did not answer: nothing is judged
    assert look(busy, t + 700) == 0 and look(busy, t + 750) == 0 and wa.request_file(tmp_path, rid).exists()
    look(busy, t + 765)
    assert not wa.request_file(tmp_path, rid).exists()


def test_a_request_whose_hook_died_is_not_offered(tmp_path):
    rid = put(tmp_path)
    beat(tmp_path, rid, time.time() - wa.STALE_S - 5)
    assert wa.pending(tmp_path, {"7de46424": "blocked"}) == [] and wa.request_file(tmp_path, rid).exists()
    beat(tmp_path, rid, time.time())                                                    # the machine slept: its hook is back
    assert len(wa.pending(tmp_path, {"7de46424": "blocked"})) == 1


def test_one_bad_file_never_hides_the_others(tmp_path, monkeypatch):
    for i, text in enumerate(("{}", '{"input":{}}', "x", json.dumps({"id": "7de46424-1000000004", "tool": "Bash", "input": {"command": 5}, "at": 1}))):
        (tmp_path / f"7de46424-100000000{i + 1}.json").write_text(text, encoding="utf-8")
    put(tmp_path, {**ASK, "tool_input": {"questions": 5}})
    put(tmp_path)
    assert "docker run" in wa.pending(tmp_path, {"7de46424": "blocked"})[-1]["what"]
    monkeypatch.setattr(wa.Path, "unlink", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    wa.pending(tmp_path, {}, now=time.time() + 500)
    assert wa.pending(tmp_path, {}, now=time.time() + 5000) == []


def test_what_a_dead_hook_left_is_swept(tmp_path):
    for name in ("7de46424-1000000001.answer", "7de46424-1000000001.taken", "x.tmp"):
        (tmp_path / name).write_text("secret", encoding="utf-8")
    wa.pending(tmp_path, {}, now=time.time() + wa.LEFTOVER_S + 60)
    assert list(tmp_path.iterdir()) == []


def test_everything_that_decides_what_happens_is_shown(tmp_path):
    put(tmp_path, {**BASH, "tool_input": {"command": "make", "dangerouslyDisableSandbox": True}})
    put(tmp_path, {**BASH, "tool_name": "mcp__ssh__exec", "tool_input": {"host": "production", "command": "systemctl restart app"}})
    a, b = wa.pending(tmp_path, {"7de46424": "blocked"})
    assert a["what"] == "make" and "dangerouslyDisableSandbox" in a["also"] and a["cwd"] == "/p/w"
    assert "production" in b["what"] and "systemctl restart app" in b["what"]


def test_a_secret_in_a_question_is_hidden_but_the_answer_keeps_the_real_option(tmp_path):
    q = [{"question": "Use TOKEN=hunter2hunter2?", "options": [{"label": "password=hunter2hunter2"}, {"label": ""}, {"label": "No"}]}]
    rid = put(tmp_path, {**ASK, "tool_input": {"questions": q}})
    (v,) = wa.pending(tmp_path, {"7de46424": "blocked"})
    assert "hunter2" not in json.dumps(v) and len(v["questions"][0]["options"]) == 2
    wa.decide(tmp_path, rid, {"decision": "allow", "answers": {"0": {"options": [0], "note": ""}}})
    assert decision(tmp_path, rid)["updatedInput"]["answers"] == {"Use TOKEN=hunter2hunter2?": "password=hunter2hunter2"}


def decision(folder, rid):
    return json.loads(wa.answer_file(folder, rid).read_text(encoding="utf-8"))["hookSpecificOutput"]["decision"]


def test_allow_and_deny(tmp_path):
    a, b = put(tmp_path), put(tmp_path)
    wa.decide(tmp_path, a, {"decision": "allow"})
    wa.decide(tmp_path, b, {"decision": "deny", "message": "Use port 9000"})
    assert decision(tmp_path, a) == {"behavior": "allow"}
    assert decision(tmp_path, b)["behavior"] == "deny" and "Use port 9000" in decision(tmp_path, b)["message"]
    assert wa.pending(tmp_path, {"7de46424": "blocked"}) == []                          # answered: not asked again


def test_a_question_is_answered_with_the_users_words(tmp_path):
    rid = put(tmp_path, ASK)
    for bad in (None, {}, {"0": {}}, {"0": {"options": [2]}}, {"0": {"options": ["Blue"]}}, {"0": {"options": [True]}}, {"0": {"note": 4}}):
        with pytest.raises(ValueError):
            wa.decide(tmp_path, rid, {"decision": "allow", "answers": bad})
    wa.decide(tmp_path, rid, {"decision": "allow", "answers": {"0": {"options": [1], "note": " a dark one "}}})
    assert decision(tmp_path, rid) == {"behavior": "allow", "updatedInput": {"questions": QUESTIONS, "answers": {"Which colour?": "Blue — a dark one"}}}


def test_the_same_question_twice_keeps_both_answers(tmp_path):
    rid = put(tmp_path, {**ASK, "tool_input": {"questions": QUESTIONS * 2}})
    wa.decide(tmp_path, rid, {"decision": "allow", "answers": {"0": {"options": [0]}, "1": {"note": "two"}}})
    assert decision(tmp_path, rid)["updatedInput"]["answers"] == {"Which colour?": "Red; two"}


def test_an_answer_nobody_takes_is_withdrawn_and_said(tmp_path):
    rid = put(tmp_path)
    with pytest.raises(ValueError, match="did not take"):
        wa.answer(tmp_path, rid, {"decision": "allow"}, wait_s=0.3)
    assert not wa.answer_file(tmp_path, rid).exists() and len(wa.pending(tmp_path, {"7de46424": "blocked"})) == 1


def _log(path, *entries):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(x) + "\n" for x in entries))


def _use(i):
    return {"message": {"content": [{"type": "tool_use", "id": i, "name": "Bash", "input": BASH["tool_input"]}]}}


def _done(i):
    return {"message": {"content": [{"type": "tool_result", "tool_use_id": i, "content": "ok"}]}}


def test_a_call_answered_in_the_terminal_ends_its_hook(tmp_path):
    """Claude Code logs the call BEFORE it asks, and the result after it ran (seen in a real log)."""
    log, asks = tmp_path / "log.jsonl", tmp_path / "asks"
    _log(log, "odd", _use("t0"), _done("t0"), _use("t1"))                               # t0: the same command, allowed earlier
    p = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "workerask.py"), str(asks)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    p.stdin.write(json.dumps({**BASH, "transcript_path": str(log)}).encode("utf-8"))
    p.stdin.close()
    time.sleep(wa.BEAT_S + 2)
    assert p.poll() is None and len(wa.pending(asks, None)) == 1                        # still waiting
    _log(log, _done("t1"))
    assert p.wait(timeout=wa.BEAT_S + 5) == 0 and p.stdout.read() == b"" and list(asks.iterdir()) == []
    p.stdout.close()


def test_a_backup_never_copies_what_workers_ask(tmp_path):
    import home
    put(tmp_path / "state" / "asks")
    (tmp_path / "state" / "features.json").write_text("{}", encoding="utf-8")
    d = home.backup(tmp_path, "t")
    assert (d / "state" / "features.json").is_file() and not (d / "state" / "asks").exists()


@pytest.mark.parametrize("rid", ["", "../x", "7de46424-1", "7de46424-12345/..", None])
def test_an_unknown_request_is_refused(tmp_path, rid):
    with pytest.raises(ValueError):
        wa.decide(tmp_path, rid, {"decision": "allow"})


def test_a_bad_or_second_answer_is_refused(tmp_path):
    rid = put(tmp_path)
    for body in ({}, {"decision": "always"}, {"decision": "deny", "message": "x" * 5000}, {"decision": "deny", "message": 3}):
        with pytest.raises(ValueError):
            wa.decide(tmp_path, rid, body)
    wa.decide(tmp_path, rid, {"decision": "deny"})
    with pytest.raises(ValueError):
        wa.decide(tmp_path, rid, {"decision": "allow"})


def hook(folder, stdin, **kw):
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "workerask.py"), str(folder)], input=stdin, capture_output=True,
                          text=True, encoding="utf-8", timeout=30, **kw)


def test_the_hook_waits_for_the_answer_prints_it_and_leaves_nothing_behind(tmp_path):
    def reply():
        for _ in range(100):
            found = wa.pending(tmp_path, {"7de46424": "blocked"})
            if found:
                return wa.answer(tmp_path, found[0]["id"], {"decision": "allow"})
            time.sleep(0.1)
    t = threading.Thread(target=reply)
    t.start()
    r = hook(tmp_path, json.dumps(BASH))
    t.join()
    assert json.loads(r.stdout)["hookSpecificOutput"] == {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}
    assert list(tmp_path.iterdir()) == []


def test_the_hook_ends_silently_when_the_request_was_settled_elsewhere(tmp_path):
    def drop():
        for _ in range(100):
            for p in tmp_path.glob("*.json"):
                time.sleep(0.2)
                return p.unlink()
            time.sleep(0.1)
    t = threading.Thread(target=drop)
    t.start()
    r = hook(tmp_path, json.dumps(BASH))
    t.join()
    assert (r.returncode, r.stdout) == (0, "")


@pytest.mark.parametrize("stdin", ["", "not json", "[]", json.dumps({"tool_name": "Bash"})])
def test_a_hook_that_cannot_read_its_input_leaves_the_normal_prompt(tmp_path, stdin):
    r = hook(tmp_path, stdin)
    assert (r.returncode, r.stdout) == (0, "") and list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_raw_request_is_only_readable_by_the_user(tmp_path):
    assert wa.request_file(tmp_path, put(tmp_path)).stat().st_mode & 0o077 == 0


# ---- every launch carries the hook ----
def test_the_plugin_is_written_once_and_calls_this_chief(tmp_path):
    d = wa.plugin(tmp_path / "with space")
    h = json.loads((d / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PermissionRequest"][0]
    assert h["matcher"] == "*" and h["hooks"][0]["timeout"] >= 86400 and "workerask.py" in h["hooks"][0]["command"]
    assert json.loads((d / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"]
    stamp = (d / "hooks" / "hooks.json").stat().st_mtime_ns
    assert wa.plugin(tmp_path / "with space") == d and (d / "hooks" / "hooks.json").stat().st_mtime_ns == stamp


def test_the_worker_plugin_content_is_fixed(tmp_path):
    """The exact files: `write_plugin` is shared with the test-slot guard, and a change there must not reach this plugin by accident."""
    d = wa.plugin(tmp_path)
    command = f'"{Path(sys.executable).as_posix()}" "{Path(wa.__file__).resolve().as_posix()}" "{(tmp_path / "asks").as_posix()}"'
    about = {"name": "chief-worker", "version": "1.0.0", "description": "Asks the user on the Chief's dashboard"}
    hooks = {"hooks": {"PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": 604800}]}]}}
    assert d == tmp_path / "worker-plugin"
    assert (d / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8") == json.dumps(about, indent=1)
    assert (d / "hooks" / "hooks.json").read_text(encoding="utf-8") == json.dumps(hooks, indent=1)


def test_curator_and_sanitizer_are_not_guarded(tmp_path, monkeypatch):
    class Started:
        returncode, stdout, stderr = 0, "backgrounded · abc12345", ""
    seen = {}
    monkeypatch.setattr(chief.subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd) or Started)
    monkeypatch.setattr(chief, "record_worker", lambda w: None)
    chief.launch_sanitizer("check", tmp_path / "run")
    for cmd in (chief.curator_command(tmp_path, "x")[0], seen["cmd"]):
        opts = cmd[:cmd.index("--")]
        assert [opts[i + 1] for i, c in enumerate(opts) if c == "--plugin-dir"] == [str(chief.STATE / "worker-plugin")]


def test_every_worker_is_launched_with_it_a_model_profile_too(tmp_path, monkeypatch):
    monkeypatch.setattr(chief, "STATE", tmp_path)
    monkeypatch.setattr(chief, "model_profiles", lambda: {"qwen": {"settings": "/x/q.json", "local": True, "max_running": 1}})
    p = {"name": "Alfa", "slug": "alfa", "path": str(tmp_path), "hub": ""}
    for model in (None, "opus", "qwen"):
        _, cmd, _ = chief.build_command(p, "do it", model=model)
        assert cmd[cmd.index("--plugin-dir") + 1] == str(tmp_path / "worker-plugin") and cmd.index("--plugin-dir") < cmd.index("--")
    assert "--plugin-dir" in chief.curator_command(tmp_path, "x")[0]


# ---- the alert ----
def test_the_alert_carries_the_request_at_once_and_names_the_request(tmp_path):
    w = {"id": "7de46424", "state": "blocked", "project": "demo-app", "name": "add-build-15", "request": "r-1", "waiting_for": "permission prompt"}
    put(tmp_path)
    put(tmp_path, ASK)
    asks = wa.pending(tmp_path, {"7de46424": "blocked"})
    shown, _ = Alerts().update(Alerts.items([w], [{"id": "r-1", "title": "Add clients", "status": "working"}], asks), now=100.0)
    assert [a["ask"]["kind"] for a in shown] == ["permission", "question"] and {a["title"] for a in shown} == {"Add clients"}
    assert {a["worker"] for a in shown} == {"7de46424"}


def test_a_stuck_worker_whose_request_is_not_known_still_says_which_worker_it_is():
    w = {"id": "7de46424", "state": "blocked", "project": "demo-app", "name": "old", "waiting_for": "permission prompt"}
    al = Alerts()
    al.update(Alerts.items([w], []), now=0.0)
    (a,), _ = al.update(Alerts.items([w], []), now=500.0)
    assert a["worker"] == "7de46424" and "ask" not in a


# ---- the routes ----
@pytest.fixture
def server(tmp_path, monkeypatch):
    import server as s
    monkeypatch.setattr(s.chief, "STATE", tmp_path)
    monkeypatch.setattr(s.chief, "load_workers", lambda: [{"id": "7de46424", "name": "w"}])
    return s


def route(s, path, body):
    h = object.__new__(s.Handler)
    h._lang = "en"
    return h._route(path, body)


def test_the_answer_route(server, tmp_path, monkeypatch):
    from features import FeatureError
    rid = put(tmp_path / "asks")
    monkeypatch.setattr(wa, "answer", wa.decide)                                        # no hook here to take it
    assert route(server, f"/api/asks/{rid}/answer", {"decision": "allow"}) == {"ok": True}
    assert decision(tmp_path / "asks", rid) == {"behavior": "allow"}
    with pytest.raises(FeatureError):
        route(server, f"/api/asks/{rid}/answer", {"decision": "deny"})


def test_only_a_worker_of_this_chief_can_be_stopped(server, monkeypatch):
    from features import FeatureError
    stopped = []
    monkeypatch.setattr(server.chief, "stop_problem", lambda i: stopped.append(i))
    assert route(server, "/api/workers/7de46424/stop", {}) == {"ok": True}
    with pytest.raises(FeatureError):
        route(server, "/api/workers/11112222/stop", {})
    assert stopped == ["7de46424"]
    monkeypatch.setattr(server.chief, "stop_problem", lambda i: "what claude said")
    with pytest.raises(FeatureError, match="could not be stopped: what claude said"):
        route(server, "/api/workers/7de46424/stop", {})


def test_the_terminal_is_shown_readable_and_without_secrets(server, monkeypatch):
    raw = "\x1b[2J\x1b[1;1HBash\x1b[1Ccommand\x1b[2;1HJWT_SECRET=hunter2hunter2 run\x1b[3;1H\x1b[38;5;1mDo\x1b[1Cyou\x1b[1Cwant\x1b[0m to proceed?"
    monkeypatch.setattr(server.chief.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, raw, ""))
    text = server.chief.worker_terminal("7de46424")
    assert "Bash command" in text and "Do you want to proceed?" in text and "hunter2" not in text and "\x1b" not in text
    assert server.chief.worker_terminal("11112222") is None


def test_alerts_stay_as_they_were_while_claude_cannot_be_asked(server, monkeypatch):
    old = [{"key": "ask:a", "ask": {"id": "a"}}, {"key": "ask:b", "ask": {"id": "b"}}, {"key": "failed:x"}]
    monkeypatch.setattr(server, "_last_alerts", old)
    assert server._alerts_now(None, [], [], [{"id": "a"}]) == ([old[0], old[2]], [])    # b was answered meanwhile


def test_a_secret_broken_over_two_screen_lines_is_hidden(server, monkeypatch):
    raw = "\x1b[1;1HJWT_SECRET=hunter2hunt\x1b[2;1Her2hunter2 run\x1b[3;1HDo you want to proceed?"
    monkeypatch.setattr(server.chief.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, raw, ""))
    assert "er2hunter2" not in server.chief.worker_terminal("7de46424")
