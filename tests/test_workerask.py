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


def put(folder, event=BASH, age=0):
    rid = wa.submit(folder, event)
    if age:
        p = wa.request_file(folder, rid)
        d = json.loads(p.read_text(encoding="utf-8"))
        p.write_text(json.dumps({**d, "at": d["at"] - age}), encoding="utf-8")
    return rid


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


def test_only_a_worker_that_is_waiting_shows_its_request_and_old_ones_are_dropped(tmp_path):
    old = put(tmp_path, age=wa.GRACE_S + 5)
    assert wa.pending(tmp_path, None) and wa.request_file(tmp_path, old).exists()       # claude did not answer: nothing is dropped
    assert wa.pending(tmp_path, {"7de46424": "working"}) == []                          # answered in the terminal, or the worker ended
    assert not wa.request_file(tmp_path, old).exists()
    new = put(tmp_path)
    assert wa.pending(tmp_path, {"7de46424": "working"}) == [] and wa.request_file(tmp_path, new).exists()   # its state may be a moment late


def decision(folder, rid):
    return json.loads(wa.answer_file(folder, rid).read_text(encoding="utf-8"))["hookSpecificOutput"]["decision"]


def test_allow_and_deny(tmp_path):
    a, b = put(tmp_path), put(tmp_path)
    wa.answer(tmp_path, a, {"decision": "allow"})
    wa.answer(tmp_path, b, {"decision": "deny", "message": "Use port 9000"})
    assert decision(tmp_path, a) == {"behavior": "allow"}
    assert decision(tmp_path, b)["behavior"] == "deny" and "Use port 9000" in decision(tmp_path, b)["message"]
    assert wa.pending(tmp_path, {"7de46424": "blocked"}) == []                          # answered: not asked again


def test_a_question_is_answered_with_the_users_words(tmp_path):
    rid = put(tmp_path, ASK)
    with pytest.raises(ValueError):
        wa.answer(tmp_path, rid, {"decision": "allow"})                                 # no answer given
    with pytest.raises(ValueError):
        wa.answer(tmp_path, rid, {"decision": "allow", "answers": {"Something else?": "x"}})
    wa.answer(tmp_path, rid, {"decision": "allow", "answers": {"Which colour?": "Blue, a dark one"}})
    assert decision(tmp_path, rid) == {"behavior": "allow", "updatedInput": {"questions": QUESTIONS, "answers": {"Which colour?": "Blue, a dark one"}}}


@pytest.mark.parametrize("rid", ["", "../x", "7de46424-1", "7de46424-12345/..", None])
def test_an_unknown_request_is_refused(tmp_path, rid):
    with pytest.raises(ValueError):
        wa.answer(tmp_path, rid, {"decision": "allow"})


def test_a_bad_or_second_answer_is_refused(tmp_path):
    rid = put(tmp_path)
    for body in ({}, {"decision": "always"}, {"decision": "deny", "message": "x" * 5000}, {"decision": "deny", "message": 3}):
        with pytest.raises(ValueError):
            wa.answer(tmp_path, rid, body)
    wa.answer(tmp_path, rid, {"decision": "deny"})
    with pytest.raises(ValueError):
        wa.answer(tmp_path, rid, {"decision": "allow"})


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
    w = {"id": "7de46424", "state": "blocked", "project": "LexIA", "name": "add-build-15", "request": "r-1", "waiting_for": "permission prompt"}
    put(tmp_path)
    put(tmp_path, ASK)
    asks = wa.pending(tmp_path, {"7de46424": "blocked"})
    shown, _ = Alerts().update(Alerts.items([w], [{"id": "r-1", "title": "Add clients", "status": "working"}], asks), now=100.0)
    assert [a["ask"]["kind"] for a in shown] == ["permission", "question"] and {a["title"] for a in shown} == {"Add clients"}
    assert {a["worker"] for a in shown} == {"7de46424"}


def test_a_stuck_worker_whose_request_is_not_known_still_says_which_worker_it_is():
    w = {"id": "7de46424", "state": "blocked", "project": "LexIA", "name": "old", "waiting_for": "permission prompt"}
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


def test_the_answer_route(server, tmp_path):
    from features import FeatureError
    rid = put(tmp_path / "asks")
    assert route(server, f"/api/asks/{rid}/answer", {"decision": "allow"}) == {"ok": True}
    assert decision(tmp_path / "asks", rid) == {"behavior": "allow"}
    with pytest.raises(FeatureError):
        route(server, f"/api/asks/{rid}/answer", {"decision": "deny"})


def test_only_a_worker_of_this_chief_can_be_stopped(server, monkeypatch):
    from features import FeatureError
    stopped = []
    monkeypatch.setattr(server.chief, "stop_worker", lambda i: stopped.append(i) or True)
    assert route(server, "/api/workers/7de46424/stop", {}) == {"ok": True}
    with pytest.raises(FeatureError):
        route(server, "/api/workers/11112222/stop", {})
    assert stopped == ["7de46424"]


def test_the_terminal_is_shown_readable_and_without_secrets(server, monkeypatch):
    raw = "\x1b[2J\x1b[1;1HBash\x1b[1Ccommand\x1b[2;1HJWT_SECRET=hunter2hunter2 run\x1b[3;1H\x1b[38;5;1mDo\x1b[1Cyou\x1b[1Cwant\x1b[0m to proceed?"
    monkeypatch.setattr(server.chief.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, raw, ""))
    text = server.chief.worker_terminal("7de46424")
    assert "Bash command" in text and "Do you want to proceed?" in text and "hunter2" not in text and "\x1b" not in text
    assert server.chief.worker_terminal("11112222") is None
