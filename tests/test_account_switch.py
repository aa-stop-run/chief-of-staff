"""A phase stopped by one account's limit (or expired login) goes on in the other account, once its old session has really ended."""
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
from features import LIMIT_GRACE_S, MAX_LIMIT_RESUMES, Features  # noqa: E402
from test_auto_review import Fake, finish_stage  # noqa: E402
from test_limit_pause import RESET, Limits  # noqa: E402


class Accounts:
    """What the server passes: which other account is free, which workers lost their login, and how to end a session for good."""

    def __init__(self, fake, limits):
        self.fake, self.limits = fake, limits
        self.free, self.lost, self.stubborn, self.ended = "Conta 2", set(), False, []

    def other(self, worker_id):
        return self.free

    def lost_login(self, worker_id):
        return worker_id in self.lost

    def end(self, worker_id):
        if self.stubborn:
            return False
        self.ended.append(worker_id)
        self.fake.active.discard(worker_id)
        return True


@pytest.fixture
def env(tmp_path):
    fake, limits = Fake(), Limits()
    acc = Accounts(fake, limits)
    fs = Features(tmp_path, fake.launch, fake.is_active, auto_review=True, limit=limits, accounts=acc)
    return fs, fake, limits, tmp_path, acc


def card(fs, f):
    return next(x for x in fs.list() if x["id"] == f["id"])


def events(c):
    return [(h["event"], h.get("note", "")) for h in c["history"]]


def test_paused_phase_restarts_on_the_other_account(env):
    fs, fake, limits, _, acc = env
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    assert fs.switch_accounts() == [f["id"]]
    c = card(fs, f)
    assert acc.ended == ["w1"] and c["worker_id"] == "w2" and c["status"] == "working" and "paused" not in c
    assert ("switched account", "Conta 2") in events(c)


def test_a_worker_that_died_at_the_limit_switches_too(env):
    fs, fake, limits, _, acc = env
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    fake.active.discard("w1")
    assert card(fs, f)["status"] == "failed"
    assert fs.switch_accounts() == [f["id"]] and card(fs, f)["status"] == "working"


def test_feedback_is_kept_on_a_switch(env):
    fs, fake, limits, root, _ = env
    f = fs.create("Alfa", "Login", "x", None)
    finish_stage(fs, fake, root, f["id"], "spec.md")
    fs.revise(f["id"], "use passkeys instead")
    limits.hit("w2")
    card(fs, f)
    fs.switch_accounts()
    assert "use passkeys instead" in fake.calls[2]["task"]


def test_check_phase_restarts_as_a_check(env):
    fs, fake, limits, root, _ = env
    f = fs.create("Alfa", "Login", "x", None)
    finish_stage(fs, fake, root, f["id"], "spec.md")
    fs.approve(f["id"])
    finish_stage(fs, fake, root, f["id"], "plan.md")                          # w3 validates the plan
    limits.hit("w3")
    assert card(fs, f)["pv"]["checking"]
    fs.switch_accounts()
    c = card(fs, f)
    assert c["pv"]["checking"] and c["worker_id"] == "w4" and "plan-review.md" in fake.calls[3]["task"]
    assert (root / "features" / f["id"] / "plan.md").is_file()


def test_no_switch_when_all_are_blocked(env):
    fs, fake, limits, _, acc = env
    acc.free = None
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    assert fs.switch_accounts() == [] and len(fake.calls) == 1 and "paused" in card(fs, f) and not acc.ended
    assert fs.auto_resume(RESET + timedelta(seconds=LIMIT_GRACE_S + 5)) == [f["id"]]      # then the reset is waited for, as before


def test_no_switch_when_the_session_does_not_stop(env):
    fs, fake, limits, _, acc = env
    acc.stubborn = True
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    assert fs.switch_accounts() == [] and len(fake.calls) == 1 and "paused" in card(fs, f)


def test_a_worker_that_carried_on_is_left_alone(env):
    fs, fake, limits, _, acc = env
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    limits.by_worker.clear()
    assert fs.switch_accounts() == [] and not acc.ended


@pytest.mark.parametrize("kind,first,text", [
    ("ship", "report.md", "## Ready to publish"),
    ("release", None, None)])
def test_publication_and_promotion_wait(env, kind, first, text):
    fs, fake, limits, root, acc = env
    f = fs.create("Alfa", "Out", "x", None, kind=kind)
    if first:
        finish_stage(fs, fake, root, f["id"], first, text)
        fs.approve(f["id"])
    else:                                                                    # its gates are tested elsewhere: straight to the promotion
        data = fs._load()
        data[0].update(stage="review", step="review")
        fs._save(data)
    limits.hit(card(fs, f)["worker_id"])
    assert card(fs, f)["status"] == "failed"
    n = len(fake.calls)
    assert fs.switch_accounts() == [] and len(fake.calls) == n and not acc.ended


def test_switch_does_not_count_as_a_resume(env):
    fs, fake, limits, *_ = env
    f = fs.create("Alfa", "Login", "x", None)
    for n in range(MAX_LIMIT_RESUMES + 2):
        limits.by_worker.clear()
        limits.hit(f"w{n + 1}")
        card(fs, f)
        assert fs.switch_accounts() == [f["id"]]
    assert "limit_resumes" not in card(fs, f)


def test_a_launch_that_fails_leaves_the_request_failed_and_said(env):
    fs, fake, limits, *_ = env
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)

    def broken(*a, **k):
        raise RuntimeError("not trusted")

    fs._launch = broken
    assert fs.switch_accounts() == []
    c = fs._load()[0]
    assert c["status"] == "failed" and c["history"][-1]["event"] == "resume failed"


def test_an_expired_login_moves_the_phase_on_a_few_times_at_most(env):
    fs, fake, limits, _, acc = env
    f = fs.create("Alfa", "Login", "x", None)
    for n in range(MAX_LIMIT_RESUMES):
        acc.lost = {f"w{n + 1}"}
        assert fs.switch_accounts() == [f["id"]]
    acc.lost = {f"w{MAX_LIMIT_RESUMES + 1}"}
    assert fs.switch_accounts() == [] and len(fake.calls) == MAX_LIMIT_RESUMES + 1
    assert ("switched account", "Conta 2: the login had expired") in events(card(fs, f))


def test_a_request_that_is_waiting_for_the_user_is_never_touched(env):
    fs, fake, limits, root, acc = env
    f = fs.create("Alfa", "Login", "x", None)
    finish_stage(fs, fake, root, f["id"], "spec.md")
    acc.lost = {"w1"}
    limits.hit("w1")
    assert fs.switch_accounts() == [] and card(fs, f)["status"] == "awaiting"


def test_without_accounts_waits_for_the_reset(tmp_path):
    fake, limits = Fake(), Limits()
    fs = Features(tmp_path, fake.launch, fake.is_active, limit=limits)
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    assert fs.switch_accounts() == [] and len(fake.calls) == 1


def test_a_launch_that_keeps_failing_is_tried_once(env):
    fs, fake, limits, *_ = env
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    tries = []

    def broken(*a, **k):
        tries.append(1)
        raise RuntimeError("not trusted")

    works, fs._launch = fs._launch, broken
    for _ in range(5):
        fs.switch_accounts()
        card(fs, f)
    assert len(tries) == 1 and len([e for e in events(card(fs, f)) if e[0] == "switched account"]) == 1
    fs._launch = works
    fs.retry(f["id"])                                                        # the user's «Try again»
    assert card(fs, f)["status"] == "working" and card(fs, f)["worker_id"] == "w2"


def test_one_request_that_breaks_does_not_repeat_the_others(env, monkeypatch):
    fs, fake, limits, *_ = env
    a, b = fs.create("Alfa", "A", "x", None), fs.create("Alfa", "B", "x", None)
    limits.hit("w1")
    limits.hit("w2")
    fs.list()
    start = fs._start

    def sometimes(rows, f, feedback):
        if f["id"] == b["id"]:
            raise PermissionError("the file is open")
        start(rows, f, feedback)

    monkeypatch.setattr(fs, "_start", sometimes)
    for _ in range(3):
        fs.switch_accounts()
    assert len(fake.calls) == 3 and card(fs, a)["worker_id"] == "w3" and card(fs, b)["status"] == "failed"


def test_the_lock_is_free_while_an_account_is_asked_and_the_answer_checked_again(env):
    import threading
    fs, fake, limits, _, acc = env
    f = fs.create("Alfa", "Login", "x", None)
    limits.hit("w1")
    card(fs, f)
    end, seen = acc.end, []

    def slow_end(worker_id):
        t = threading.Thread(target=lambda: (fs.cancel(f["id"]), seen.append(1)))    # the user, meanwhile
        t.start()
        t.join(5)
        return end(worker_id)

    acc.end = slow_end
    assert fs.switch_accounts() == [] and seen == [1] and len(fake.calls) == 1 and card(fs, f)["status"] == "cancelled"


# ---- ending a session for good (chief.end_worker) ----
@pytest.mark.parametrize("states,ended", [(["idle", "stopped"], True), (["stopped"], True), ([], True), (["working"] * 9, False), ([None] * 9, False)])
def test_a_session_counts_as_ended_only_when_the_list_says_so(monkeypatch, states, ended):
    seen = list(states)

    def listing(account):
        if not seen:
            return []
        st = seen.pop(0)
        return None if st is None else [{"id": "aaaaaaaa", "kind": "background", "state": st}]

    monkeypatch.setattr(chief, "_agents_of", listing)
    monkeypatch.setattr(chief, "stop_worker", lambda wid: True)
    monkeypatch.setattr(chief.time, "sleep", lambda s: None)
    assert chief.end_worker("aaaaaaaa") is ended


def test_a_session_nobody_lists_and_that_could_not_be_stopped_is_not_ended(monkeypatch):
    monkeypatch.setattr(chief, "_agents_of", lambda account: [])
    monkeypatch.setattr(chief, "stop_worker", lambda wid: False)
    monkeypatch.setattr(chief.time, "sleep", lambda s: None)
    assert chief.end_worker("aaaaaaaa") is False


def test_a_worker_of_an_account_that_was_renamed_is_never_taken_as_ended(monkeypatch):
    monkeypatch.setattr(chief, "load_workers", lambda: [{"id": "aaaaaaaa", "account": "Conta 2"}])
    monkeypatch.setitem(chief.CFG, "accounts", [{"name": "Conta 1"}, {"name": "Outra", "config_dir": str(Path.home() / ".claude-2")}])
    monkeypatch.setattr(chief, "_agents_of", lambda account: [])
    monkeypatch.setattr(chief, "stop_worker", lambda wid: True)
    assert chief.end_worker("aaaaaaaa") is False
