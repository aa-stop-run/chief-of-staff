"""Stopping a worker whose process already ended: Claude Code closes a session left waiting for about an hour (and a reboot ends them all)
but keeps it listed as `blocked`, and `claude stop` only works while its background service runs (checked with 2.1.358)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chief  # noqa: E402

WID = "3157102d"
NO_SERVICE = f"couldn't confirm {WID} was stopped — the background service may be restarting. Try again in a moment."


class Claude:
    """A fake `claude` whose `stop` needs the background service, like the real one."""

    def __init__(self, state="blocked", starts=True, up=False, slow=0):
        self.state, self.starts, self.up, self.slow, self.calls, self.started, self.envs = state, starts, up, slow, [], 0, []

    def run(self, cmd, **kw):
        self.calls.append(cmd[1:])
        self.envs.append((kw.get("env") or {}).get("CLAUDE_CONFIG_DIR"))
        out, err, code = "", "", 0
        if cmd[1] == "agents":
            out = json.dumps([{"id": WID, "kind": "background", "state": self.state}] if self.state else [])
        elif cmd[1] == "stop":
            if self.up and self.slow:
                self.slow -= 1
                err, code = NO_SERVICE, 1
            elif self.up:
                self.state = "stopped"
            else:
                err, code = NO_SERVICE, 1
        elif cmd[1:3] == ["daemon", "stop"]:
            self.up = False
        return subprocess.CompletedProcess(cmd, code, out, err)

    def popen(self, cmd, **kw):
        assert cmd == ["claude", "daemon", "run"]
        self.started += 1
        self.envs.append((kw.get("env") or {}).get("CLAUDE_CONFIG_DIR"))
        self.up = self.starts
        fake = self

        class Proc:
            def poll(self):
                return None if fake.up else 1

            def wait(self, timeout=None):
                return 0
        return Proc()


@pytest.fixture
def use(monkeypatch):
    def install(fake):
        monkeypatch.setattr(chief.subprocess, "run", fake.run)
        monkeypatch.setattr(chief.subprocess, "Popen", fake.popen)
        monkeypatch.setattr(chief.time, "sleep", lambda s: None)
        monkeypatch.setattr(chief, "load_workers", lambda: [{"id": WID}])
        return fake
    return install


def test_a_session_whose_process_ended_is_stopped_by_starting_the_service(use):
    fake = use(Claude())
    assert chief.stop_worker(WID) is True
    assert fake.state == "stopped" and fake.started == 1


def test_the_service_started_for_it_is_closed_without_touching_other_workers(use):
    fake = use(Claude())
    chief.stop_worker(WID)
    assert fake.calls[-1] == ["daemon", "stop", "--any", "--keep-workers"] and not fake.up


def test_it_waits_for_the_service_to_be_ready(use):
    fake = use(Claude(slow=2))
    assert chief.stop_worker(WID) is True and fake.started == 1


def test_a_live_worker_is_stopped_as_always(use):
    fake = use(Claude(up=True))
    assert chief.stop_worker(WID) is True
    assert fake.calls == [["stop", WID]] and not fake.started


@pytest.mark.parametrize("state", ["stopped", "done", None])
def test_nothing_is_started_for_a_session_that_is_not_open(use, state):
    fake = use(Claude(state=state))
    assert chief.stop_worker(WID) is False and not fake.started


def test_a_service_somebody_else_started_is_left_running(use):
    fake = use(Claude(starts=False))                     # ours exits at once, as it does when another one already runs
    assert chief.stop_worker(WID) is False
    assert not any(c[:2] == ["daemon", "stop"] for c in fake.calls)


def test_the_reason_is_what_claude_code_said(use):
    use(Claude(starts=False))
    assert chief.stop_problem(WID) == NO_SERVICE


def test_everything_runs_on_the_workers_account(use, monkeypatch, tmp_path):
    second = tmp_path / "claude-2"
    second.mkdir()
    fake = use(Claude())
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1"}, {"name": "Conta 2", "config_dir": str(second)}])
    monkeypatch.setattr(chief, "load_workers", lambda: [{"id": WID, "account": "Conta 2"}])
    assert chief.stop_worker(WID) is True and set(fake.envs) == {str(second)}


def test_end_worker_confirms_a_session_whose_process_ended(use):
    use(Claude())
    assert chief.end_worker(WID) is True                 # a phase stopped by a limit can move to the other account


def test_releasing_a_worker_does_not_wait_for_the_service(use, monkeypatch):
    fake, threads = use(Claude()), []

    class Later:
        def __init__(self, target, args, daemon):
            threads.append((target, args))

        def start(self):
            pass

    monkeypatch.setattr(chief.threading, "Thread", Later)
    chief.release_worker(WID)
    assert fake.calls == [["stop", WID]] and not fake.started      # the requests are locked: only the quick try here
    target, args = threads[0]
    assert target(*args) is True and fake.state == "stopped"


def test_releasing_a_live_worker_needs_nothing_else(use, monkeypatch):
    fake = use(Claude(up=True))
    monkeypatch.setattr(chief.threading, "Thread", None)
    chief.release_worker(WID)
    assert fake.state == "stopped"
