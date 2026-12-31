"""A worker stopped by a usage limit stays stopped when only automatic lines follow the notice in its log: the notice is still read,
the request restarts after the reset, and the curator, the sanitizer and the map pause instead of counting a failure."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import planusage  # noqa: E402
import test_curation  # noqa: E402
import test_mapsync  # noqa: E402
import test_sanitize  # noqa: E402
from features import LIMIT_GRACE_S, Features  # noqa: E402
from test_auto_review import Fake  # noqa: E402
from test_planusage import api_error, log_line, zulu  # noqa: E402

AT = datetime(2026, 12, 24, 22, 55, 58)
RESET = datetime(2026, 12, 25, 2, 40)
RESET_ISO = "2026-12-25T02:40:00"
AFTER = RESET + timedelta(seconds=LIMIT_GRACE_S + 5)
LIMIT = "You've hit your 5-hour limit · resets 2:40am"
TASK_DONE = "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n</task-notification>"


def notification(at, **kw):
    return log_line("user", at, TASK_DONE, **{"origin": {"kind": "task-notification"}, "promptSource": "system", **kw})


def stopped_log(at=AT, text=LIMIT):
    """The lines of the real case: the notice, then a background task that ends almost four minutes later."""
    late = at + timedelta(seconds=230)
    return [log_line("user", at - timedelta(minutes=5), "start"), api_error(at, text),
            json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": zulu(late)}),
            json.dumps({"type": "queue-operation", "operation": "dequeue", "timestamp": zulu(late)}),
            notification(late), json.dumps({"type": "cost-state"}), json.dumps({"type": "last-prompt"})]


def assistant(at, model, text, **kw):
    return json.dumps({"type": "assistant", "timestamp": zulu(at),
                       "message": {"role": "assistant", "model": model, "content": [{"type": "text", "text": text}]}, **kw})


def write(path, lines):
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---- reading the log
def test_a_finished_background_task_after_the_notice_does_not_hide_it(tmp_path):
    n = planusage.tail_notice(write(tmp_path / "s.jsonl", stopped_log()))
    assert n and n["resume_at"] == RESET_ISO and n["at"] == "2026-12-24T22:55:58"


LATER = AT + timedelta(minutes=10)
AUTOMATIC = {
    "notification without origin": log_line("user", LATER, TASK_DONE),
    "unknown origin": log_line("user", LATER, "text", origin={"kind": "something-new"}),
    "tool result": log_line("user", LATER, [{"type": "tool_result", "tool_use_id": "t", "content": "x"}]),
    "compact summary": log_line("user", LATER, "This session is being continued", isCompactSummary=True),
    "other API error": assistant(LATER, "<synthetic>", "API Error: Server error", isApiErrorMessage=True, error="server_error"),
    "no response": assistant(LATER, "<synthetic>", "No response requested."),
}


@pytest.mark.parametrize("line", AUTOMATIC.values(), ids=AUTOMATIC.keys())
def test_automatic_lines_after_the_notice_do_not_hide_it(tmp_path, line):
    n = planusage.tail_notice(write(tmp_path / "s.jsonl", [*stopped_log()[:2], line]))
    assert n and n["resume_at"] == RESET_ISO


CONTINUED = {
    "model reply": assistant(LATER, "claude-opus-5-6", "carrying on"),
    "typed message": log_line("user", LATER, "go on", origin={"kind": "human"}, promptSource="typed"),
    "typed blocks": log_line("user", LATER, [{"type": "text", "text": "go on"}], origin={"kind": "human"}, promptSource="sdk"),
    "message without origin": log_line("user", LATER, "go on"),
}


@pytest.mark.parametrize("line", CONTINUED.values(), ids=CONTINUED.keys())
@pytest.mark.parametrize("notified_after", [False, True])
def test_a_model_reply_or_a_persons_message_after_the_notice_ends_it(tmp_path, line, notified_after):
    tail = [notification(LATER + timedelta(minutes=5))] if notified_after else []
    assert planusage.tail_notice(write(tmp_path / "s.jsonl", [*stopped_log(), line, *tail])) is None


def test_the_latest_of_two_notices_counts(tmp_path):
    second = stopped_log(AT + timedelta(hours=5), "You've hit your 5-hour limit · resets 7:40am")
    n = planusage.tail_notice(write(tmp_path / "s.jsonl", [*stopped_log(), *second]))
    assert n and n["resume_at"] == "2026-12-25T07:40:00"


# ---- the requests
@pytest.fixture
def req(tmp_path):
    """A request whose worker w1 has a real log file; the workers launched later have none."""
    fake, log = Fake(), tmp_path / "w1.jsonl"

    def make():
        return Features(tmp_path, fake.launch, fake.is_active, on_release=fake.active.discard,
                        limit=lambda wid: planusage.tail_notice(log) if wid == "w1" else None)
    fs = make()
    return fs, fake, log, make, fs.create("Alfa", "Login", "x", None)


def test_a_request_stopped_by_the_limit_restarts_once_after_the_reset(req):
    fs, fake, log, _, f = req
    write(log, stopped_log()[:2])
    assert fs.list()[0]["paused"]["until"] == RESET_ISO
    write(log, stopped_log())
    assert fs.list()[0].get("paused", {}).get("until") == RESET_ISO
    assert fs.auto_resume(RESET + timedelta(seconds=LIMIT_GRACE_S - 5)) == [] and len(fake.calls) == 1
    assert fs.auto_resume(AFTER) == [f["id"]] and fs.auto_resume(AFTER) == [] and len(fake.calls) == 2
    c = fs.list()[0]
    assert c["status"] == "working" and c["worker_id"] == "w2" and c["limit_resumes"] == 1 and "paused" not in c


def test_a_lost_pause_comes_back_after_the_chief_restarts(req):
    fs, fake, log, make, f = req
    write(log, stopped_log()[:1])
    assert "paused" not in fs.list()[0]
    write(log, stopped_log())
    again = make()                                                    # a new process: only the files are left
    assert again.list()[0].get("paused", {}).get("until") == RESET_ISO
    assert again.auto_resume(AFTER) == [f["id"]] and len(fake.calls) == 2


@pytest.mark.parametrize("line", [CONTINUED["model reply"], CONTINUED["typed message"]], ids=["model reply", "typed message"])
def test_a_worker_that_carried_on_is_not_restarted(req, line):
    fs, fake, log, _, _ = req
    write(log, stopped_log()[:2])
    assert "paused" in fs.list()[0]
    write(log, [*stopped_log(), line, notification(LATER + timedelta(minutes=5))])
    assert fs.auto_resume(AFTER) == [] and "paused" not in fs.list()[0] and fs.auto_resume(AFTER) == [] and len(fake.calls) == 1


# ---- the other automations that read the notice
def log_at(path, clock):
    """The same log, with its notice written at the automation's fake clock and a reset three hours later. Returns when to resume."""
    at = datetime.fromtimestamp(clock).replace(second=0)
    reset = at + timedelta(hours=3)
    write(path, stopped_log(at, f"You've hit your 5-hour limit · resets {reset.strftime('%I:%M%p').lower()}"))
    return reset.timestamp() + LIMIT_GRACE_S


def test_the_curator_pauses_instead_of_failing(tmp_path):
    env, log = test_curation.Env(tmp_path), tmp_path / "w.jsonl"
    env.curator._limit = lambda wid: planusage.tail_notice(log)
    env.draft()
    env.curator.tick()
    until = log_at(log, env.clock)
    env.finish_worker(remove_drafts=False)
    env.clock += 600
    env.curator.tick()
    st = env.curator.status()
    assert not st["running"] and st["attempts"] == 0 and st["paused"]["until_s"] == int(until - env.clock)


@pytest.mark.parametrize("module,job,state", [(test_sanitize, "s", "sanitize.json"), (test_mapsync, "m", "vaultmap.json")],
                         ids=["sanitizer", "map"])
def test_the_vault_checks_pause_instead_of_failing(tmp_path, module, job, state):
    env, log = module.Env(tmp_path), tmp_path / "w.jsonl"
    job = getattr(env, job)
    job._limit = lambda wid: planusage.tail_notice(log)
    job.start(force=True)
    until = log_at(log, env.t)
    env.states[env.launched[-1]["id"]] = "finished"
    env.t += 600
    job.tick()
    st = job.status()
    assert not st["running"] and st["attempts"] == 0 and "usage limit" in st["last"]["info"]
    assert json.loads((tmp_path / state).read_text(encoding="utf-8"))["paused_until"] == until
