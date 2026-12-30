"""A worker stopped by an API error: its phase waits and restarts by itself, a limited number of times; an error that does not pass fails."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import apierror  # noqa: E402
from features import FeatureError, Features  # noqa: E402
from test_auto_review import REVIEW_OK, Fake, finish_stage  # noqa: E402
from test_planusage import log_line, zulu  # noqa: E402
from test_release import PLAN as RELEASE_PLAN, report as regression  # noqa: E402

AT = datetime(2026, 12, 25, 13, 37, 52)
LOST = "API Error: Connection lost mid-response. The response above may be incomplete."


def reply(at, text="vou escrever o plano"):
    return json.dumps({"type": "assistant", "timestamp": zulu(at), "message": {
        "role": "assistant", "model": "claude-opus-5-6", "content": [{"type": "text", "text": text}]}})


def failed_call(at=AT, text=LOST, error="server_error", **kw):
    """The line Claude Code writes when it gives up on a call: the session then stops."""
    return json.dumps({"type": "assistant", "timestamp": zulu(at), "isApiErrorMessage": True, "error": error, "message": {
        "role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": text}]}, **kw})


def stopped(at=AT, **kw):
    return [log_line("user", at - timedelta(minutes=4), "start"), reply(at - timedelta(seconds=12)),
            failed_call(at, **{"apiError": "connection_failed", **kw}), json.dumps({"type": "cost-state"}), json.dumps({"type": "last-prompt"})]


class Logs:
    """Each worker's session log, read by the real reader."""

    def __init__(self, folder):
        self.folder = folder

    def write(self, wid, lines):
        (self.folder / f"{wid}.jsonl").write_text("\n".join(lines), encoding="utf-8")

    def __call__(self, wid):
        p = self.folder / f"{wid}.jsonl"
        return apierror.tail_error(p) if p.is_file() else None


@pytest.fixture
def env(tmp_path):
    fake, logs, busy, asking, background, events, limits = Fake(), Logs(tmp_path), set(), set(), set(), [], {}

    def launch(*a, **k):
        w = fake.launch(*a, **k)
        events.append(f"launch {w['id']}")
        return w

    def stop(wid):
        events.append(f"stop {wid}")
        fake.active.discard(wid)

    kw = {"is_busy": lambda w: w in busy, "on_release": stop, "limit": limits.get, "auto_review": True, "api_error": logs,
          "asking": lambda w: w in asking, "background": lambda w: w in background}
    fs = Features(tmp_path, launch, fake.is_active, **kw)
    return SimpleNamespace(fs=fs, fake=fake, logs=logs, busy=busy, asking=asking, background=background, events=events,
                           limits=limits, root=tmp_path, launch=launch, kw=kw)


def card(env, f):
    return next(x for x in env.fs.list() if x["id"] == f["id"])


def test_the_real_case_restarts_once_after_one_minute(env):
    f = env.fs.create("Alfa", "Login", "x", None)
    env.logs.write("w1", stopped())
    assert card(env, f)["status"] == "working"
    retry = env.fs.retry_api_errors
    assert retry(AT + timedelta(seconds=59)) == []
    assert retry(AT + timedelta(seconds=60)) == [f["id"]]
    assert retry(AT + timedelta(seconds=61)) == [] and len(env.fake.calls) == 2
    c = card(env, f)
    assert (c["worker_id"], c["status"], c["api_retries"]) == ("w2", "working", 1) and "api_wait" not in c
    assert env.events.index("stop w1") < env.events.index("launch w2")


def after(seconds, at=AT):
    return at + timedelta(seconds=seconds)


def history(c):
    return [h["event"] for h in c["history"]]


def created(env, **kw):
    return env.fs.create("Alfa", "Login", "x", None, **kw)


def fail_worker(env, wid, at=AT, **kw):
    """The worker's session stops at an API error and stays open, as in the real case."""
    env.logs.write(wid, stopped(at, **kw))


def test_the_restart_keeps_the_requested_changes(env):
    f = created(env)
    finish_stage(env.fs, env.fake, env.root, f["id"], "spec.md")
    env.fs.revise(f["id"], "use passkeys instead")
    fail_worker(env, "w2")
    assert env.fs.retry_api_errors(after(60)) == [f["id"]]
    assert "use passkeys instead" in env.fake.calls[2]["task"]


def test_the_card_says_it_waits_and_the_history_says_it_once(env):
    f = created(env)
    fail_worker(env, "w1")
    for _ in range(3):
        c = card(env, f)
    assert c["status"] == "working" and c["api_wait"] == {"worker": "w1", "at": AT.isoformat(), "until": after(60).isoformat(), "n": 1, "of": 3,
                                                          "wait_s": 60, "text": LOST}
    assert history(c).count("waiting after an API error") == 1 and "failed" not in history(c)
    assert c["history"][-1]["note"] == f"try 1 of 3 in 1 min: {LOST}"


def test_waits_grow_and_the_fourth_error_fails(env):
    f, at = created(env), AT
    for n, wait in enumerate((60, 300, 900), 1):
        fail_worker(env, f"w{n}", at)
        assert env.fs.retry_api_errors(after(wait - 1, at)) == []
        assert env.fs.retry_api_errors(after(wait, at)) == [f["id"]]
        at = after(wait + 30, at)
    fail_worker(env, "w4", at)
    for _ in range(3):
        c = card(env, f)
    assert c["status"] == "failed" and len(env.fake.calls) == 4 and "stop w4" in env.events and "api_wait" not in c
    assert c["api_error"] == {"worker": "w4", "text": LOST, "kind": "exhausted"}
    assert c["history"][-1]["event"] == "API error: not restarted again"
    assert env.fs.retry_api_errors(after(86400, at)) == []


@pytest.mark.parametrize("closes", [True, False])
def test_a_final_error_fails_at_once_and_stays_failed(env, closes):
    if not closes:                                                    # `claude stop` did not work: the session is still listed
        env.fs._on_release = lambda wid: env.events.append(f"stop {wid}")
    f = created(env)
    env.logs.write("w1", [failed_call(text="Prompt is too long, token=abc123secret", error="invalid_request")])
    for _ in range(3):
        c = card(env, f)
    assert (c["status"], c["api_error"]["kind"]) == ("failed", "final") and env.events.count("stop w1") == 1
    assert "Prompt is too long" in c["api_error"]["text"] and "abc123secret" not in json.dumps(c)
    assert history(c)[-1] == "API error: a retry does not help" and env.fs.retry_api_errors(after(86400)) == []


def test_the_count_starts_again(env):
    f = created(env)
    fail_worker(env, "w1")
    env.fs.retry_api_errors(after(60))
    assert card(env, f)["api_retries"] == 1
    finish_stage(env.fs, env.fake, env.root, f["id"], "spec.md")
    assert "api_retries" not in card(env, f)                          # the phase ended
    env.fs.approve(f["id"])
    env.logs.write("w3", [failed_call(error="billing_error")])
    assert card(env, f)["status"] == "failed"
    env.fs.retry(f["id"])
    c = card(env, f)
    assert c["status"] == "working" and not {"api_error", "api_retries", "api_wait"} & set(c)


def test_try_again_starts_the_count_again(env):
    f, at = created(env), AT
    for n, wait in enumerate((60, 300, 900), 1):
        fail_worker(env, f"w{n}", at)
        env.fs.retry_api_errors(after(wait, at))
        at = after(wait + 30, at)
    fail_worker(env, "w4", at)
    assert card(env, f)["status"] == "failed"
    env.fs.retry(f["id"])
    fail_worker(env, "w5", at)
    assert card(env, f)["api_wait"]["n"] == 1


def test_changing_the_kind_forgets_the_error(env):
    f = created(env)
    env.logs.write("w1", [failed_call(error="billing_error")])
    card(env, f)
    env.fs.set_kind(f["id"], "fix")
    assert "api_error" not in card(env, f)


# ---- a publication or a promotion may have run in part: never repeated by itself
def to_risky(env, kind):
    f = created(env, kind=kind)
    if kind == "release":
        finish_stage(env.fs, env.fake, env.root, f["id"], "plan.md", RELEASE_PLAN)
        env.fs.approve(f["id"])
    finish_stage(env.fs, env.fake, env.root, f["id"], "report.md", "## Ready to publish" if kind == "ship" else regression())
    return env.fs.approve(f["id"])


@pytest.mark.parametrize("error", ["server_error", "invalid_request"])
@pytest.mark.parametrize("kind", ["ship", "release"])
def test_publishing_and_promotion_are_never_repeated(env, kind, error):
    f = to_risky(env, kind)
    wid, before = f["worker_id"], len(env.fake.calls)
    env.logs.write(wid, [failed_call(error=error)])
    assert env.fs.retry_api_errors(after(86400)) == [] and len(env.fake.calls) == before
    for _ in range(3):
        c = card(env, f)
    assert (c["status"], c["api_error"]["kind"]) == ("failed", "unsafe") and "api_wait" not in c
    assert c["history"][-1]["event"] == "API error: not repeated, check what already ran"
    assert f"stop {wid}" not in env.events                            # it may have a deploy in the background


def test_a_promotion_that_finishes_later_is_shown(env):
    f = to_risky(env, "release")
    wid = f["worker_id"]
    fail_worker(env, wid)
    assert card(env, f)["status"] == "failed"
    env.busy.add(wid)                                                 # its background deploy ended and woke it up
    assert card(env, f)["status"] == "failed"
    (env.root / "features" / f["id"] / "review.md").write_text("## Promotion\nall steps passed", encoding="utf-8")
    env.busy.clear()
    c = card(env, f)
    assert c["status"] == "awaiting" and "api_error" not in c


def test_trying_a_promotion_again_never_runs_two(env):
    f = to_risky(env, "release")
    wid, before = f["worker_id"], len(env.fake.calls)
    fail_worker(env, wid)
    card(env, f)
    env.busy.add(wid)
    with pytest.raises(FeatureError, match="working again"):
        env.fs.retry(f["id"])
    assert len(env.fake.calls) == before and f"stop {wid}" not in env.events and card(env, f)["status"] == "failed"
    env.busy.clear()
    env.fs.retry(f["id"])
    assert env.events.index(f"stop {wid}") < env.events.index(f"launch w{before + 1}")


def test_a_wait_saved_on_a_promotion_is_never_acted_on(env):
    f = to_risky(env, "release")
    before = len(env.fake.calls)
    env.logs.write(f["worker_id"], stopped())
    data = env.fs._load()
    data[0]["api_wait"] = {"worker": f["worker_id"], "at": AT.isoformat(), "until": AT.isoformat(), "n": 1, "wait_s": 60, "text": LOST}
    env.fs._save(data)
    assert env.fs.retry_api_errors(after(60)) == [] and len(env.fake.calls) == before


def test_the_plan_of_a_release_restarts_like_any_phase(env):
    f = created(env, kind="release")
    fail_worker(env, "w1")
    assert env.fs.retry_api_errors(after(60)) == [f["id"]]


# ---- what is not a stop
@pytest.mark.parametrize("why", ["busy", "asking", "background", "model", "person", "limit"])
def test_a_worker_that_is_not_stopped_is_left_alone(env, why):
    f = created(env)
    fail_worker(env, "w1")
    assert "api_wait" in card(env, f)
    if why in ("busy", "asking", "background"):
        getattr(env, why).add("w1")
    elif why == "limit":
        env.limits["w1"] = {"kind": "session", "auto": False, "resume_at": after(3600).isoformat(), "text": "limit"}
    else:
        env.logs.write("w1", [*stopped(), reply(after(30)) if why == "model" else log_line("user", after(30), "carry on")])
    assert env.fs.retry_api_errors(after(60)) == [] and len(env.fake.calls) == 1        # read again right before restarting
    c = card(env, f)
    assert c["status"] == "working" and "api_wait" not in c and ("paused" in c) is (why == "limit")


def test_the_phase_restarts_once_the_background_work_has_ended(env):
    f = created(env)
    fail_worker(env, "w1")
    env.background.add("w1")
    assert env.fs.retry_api_errors(after(3600)) == [] and "stop w1" not in env.events
    env.background.clear()
    assert env.fs.retry_api_errors(after(3610)) == [f["id"]]


def test_a_final_error_does_not_end_a_session_with_background_work(env):
    f = created(env)
    env.logs.write("w1", [failed_call(error="billing_error")])
    env.background.add("w1")
    assert card(env, f)["status"] == "working" and "stop w1" not in env.events
    env.background.clear()
    assert card(env, f)["status"] == "failed"


def test_a_written_result_wins_over_the_error(env):
    f = created(env)
    fail_worker(env, "w1")
    card(env, f)
    c = finish_stage(env.fs, env.fake, env.root, f["id"], "spec.md")
    assert c["status"] == "awaiting" and "api_wait" not in c and env.fs.retry_api_errors(after(60)) == []


def test_a_second_error_of_the_same_session_counts_from_that_error(env):
    f = created(env)
    fail_worker(env, "w1")
    card(env, f)
    env.logs.write("w1", [*stopped(), *stopped(after(50))])
    assert env.fs.retry_api_errors(after(60)) == [] and card(env, f)["api_wait"]["n"] == 1
    assert env.fs.retry_api_errors(after(110)) == [f["id"]] and card(env, f)["api_retries"] == 1


def test_a_session_that_died_at_the_error_waits_and_restarts_too(env):
    f = created(env)
    fail_worker(env, "w1")
    env.fake.active.discard("w1")
    c = card(env, f)
    assert c["status"] == "working" and "failed" not in history(c)
    assert env.fs.retry_api_errors(after(60)) == [f["id"]]


def test_a_request_that_had_already_failed_is_not_restarted(env):
    f = created(env)
    env.fake.active.discard("w1")
    assert card(env, f)["status"] == "failed"
    fail_worker(env, "w1")
    assert env.fs.retry_api_errors(after(60)) == [] and card(env, f)["status"] == "failed"


def test_nothing_happens_while_sessions_cannot_be_read(env):
    f = created(env)
    fail_worker(env, "w1")
    wait = card(env, f)["api_wait"]
    env.fs._live_known = lambda: False
    assert env.fs.retry_api_errors(after(600)) == [] and card(env, f)["api_wait"] == wait
    env.fs._live_known = lambda: True
    assert env.fs.retry_api_errors(after(600)) == [f["id"]]


def test_the_wait_survives_a_chief_restart(env):
    f = created(env)
    fail_worker(env, "w1")
    env.fs.retry_api_errors(after(60))
    fail_worker(env, "w2", after(100))
    card(env, f)
    again = Features(env.root, env.launch, env.fake.is_active, **env.kw)
    assert again.api_retry_due(after(399)) is False and again.api_retry_due(after(400)) is True
    assert again.retry_api_errors(after(400)) == [f["id"]] and again.list()[0]["api_retries"] == 2


def test_cancelling_ends_the_wait(env):
    f = created(env)
    fail_worker(env, "w1")
    card(env, f)
    env.fs.ask(f["id"], "why?")
    env.logs.write("w2", stopped())
    card(env, f)
    env.fs.cancel(f["id"])
    c = card(env, f)
    assert "api_wait" not in c and "api_wait" not in c["qa"][0] and env.fs.retry_api_errors(after(9999)) == []


def test_a_restart_that_cannot_launch_fails_with_the_reason(env):
    f = created(env)
    fail_worker(env, "w1")
    env.fs._on_release = lambda wid: None                             # the old session does not close either

    def broken(*a, **k):
        raise RuntimeError("no claude, token=abc123secret")

    env.fs._launch = broken
    assert env.fs.retry_api_errors(after(60)) == []
    for _ in range(3):
        c = card(env, f)
    assert c["status"] == "failed" and c["api_error"]["kind"] == "launch" and c["api_error"]["worker"] == c["worker_id"] == "w1"
    assert "no claude" in c["api_error"]["text"] and "abc123secret" not in c["api_error"]["text"]
    assert "API restart failed" in history(c)


def two_stopped(env):
    a, b = created(env), env.fs.create("Alfa", "Other", "y", None)
    fail_worker(env, "w1")
    fail_worker(env, "w2")
    return a, b


def test_an_unexpected_failure_of_one_restart_does_not_repeat_the_others(env):
    a, b = two_stopped(env)
    start = env.fs._start

    def broken(fs, f, *args, **kw):
        if f["id"] == b["id"]:
            raise OSError("disk, token=abc123secret")
        return start(fs, f, *args, **kw)

    env.fs._start = broken
    assert env.fs.retry_api_errors(after(60)) == [a["id"]]
    assert env.fs.retry_api_errors(after(70)) == [] == env.fs.retry_api_errors(after(80))
    assert len(env.fake.calls) == 3                                   # the two first launches and one restart
    ca, cb = card(env, a), card(env, b)
    assert (ca["worker_id"], ca["status"], ca["api_retries"]) == ("w3", "working", 1)
    assert (cb["status"], cb["api_error"]["kind"]) == ("failed", "launch") and "abc123secret" not in json.dumps(cb)


def test_each_restart_is_saved_before_the_next_one(env):
    a, b = two_stopped(env)
    seen, start = {}, env.fs._start

    def spy(fs, f, *args, **kw):
        seen[f["id"]] = {x["id"]: (x["worker_id"], x.get("api_retries"), "api_wait" in x) for x in env.fs._load()}
        return start(fs, f, *args, **kw)

    env.fs._start = spy
    assert sorted(env.fs.retry_api_errors(after(60))) == sorted([a["id"], b["id"]])
    first, second = seen                                              # in the order they were restarted
    old = {a["id"]: "w1", b["id"]: "w2"}
    assert seen[first][first] == (old[first], 1, False)               # the try is counted before anything is launched
    assert seen[second][first] == ("w3", 1, False)                    # and the new worker is known before the next launch


def test_nothing_is_launched_when_the_try_cannot_be_saved(env):
    f = created(env)
    fail_worker(env, "w1")
    card(env, f)

    def full(fs):
        raise OSError("disk full")

    save, env.fs._save = env.fs._save, full
    for s in (60, 70, 80):
        with pytest.raises(OSError):
            env.fs.retry_api_errors(after(s))
    assert len(env.fake.calls) == 1 and "stop w1" not in env.events
    env.fs._save = save
    assert env.fs.retry_api_errors(after(90)) == [f["id"]]


# ---- the independent checks
@pytest.mark.parametrize("check", ["plan-review.md", "review.md"])
def test_checks_restart_as_themselves(env, check):
    f = created(env)
    finish_stage(env.fs, env.fake, env.root, f["id"], "spec.md")
    env.fs.approve(f["id"])
    finish_stage(env.fs, env.fake, env.root, f["id"], "plan.md")
    if check == "review.md":
        finish_stage(env.fs, env.fake, env.root, f["id"], "plan-review.md", REVIEW_OK)
        env.fs.approve(f["id"])
        finish_stage(env.fs, env.fake, env.root, f["id"], "report.md")
    c = card(env, f)
    n, rounds = len(env.fake.calls), c.get("rounds")
    fail_worker(env, c["worker_id"])
    assert env.fs.retry_api_errors(after(60)) == [f["id"]] and len(env.fake.calls) == n + 1
    c = card(env, f)
    assert check in env.fake.calls[-1]["task"] and c.get("rounds") == rounds and c["status"] == "working"
    assert c["pv"]["checking"] if check == "plan-review.md" else c["stage"] == "review"


@pytest.mark.with_concept
def test_the_concept_validation_restarts_as_itself(env):
    f = created(env)
    c = finish_stage(env.fs, env.fake, env.root, f["id"], "concept.md")
    assert c["cv"]["checking"]
    fail_worker(env, c["worker_id"])
    assert env.fs.retry_api_errors(after(60)) == [f["id"]]
    assert card(env, f)["cv"]["checking"] and "concept-review.md" in env.fake.calls[-1]["task"]


# ---- a model with one slot
def test_a_waiting_request_frees_its_slot_and_queues(env):
    env.fs._slots = lambda model: 1 if model == "qwen" else None
    a = env.fs.create("Alfa", "A", "x", "qwen")
    b = env.fs.create("Alfa", "B", "x", "qwen")
    assert card(env, b)["queued"]
    fail_worker(env, "w1")
    card(env, a)
    assert env.fs.start_queued() == [b["id"]]                         # the slot is free while A waits
    assert env.fs.retry_api_errors(after(60)) == []                   # A's turn came: B has the slot, so it queues
    c = card(env, a)
    assert c["queued"]["model"] == "qwen" and "api_wait" not in c and c["api_retries"] == 1
    finish_stage(env.fs, env.fake, env.root, b["id"], "spec.md")
    assert env.fs.start_queued() == [a["id"]]


# ---- an expired login: another account may take the phase before it counts as failed
def with_accounts(env):
    ended = []
    acc = SimpleNamespace(free="Conta 2", other=lambda wid: acc.free, lost_login=lambda wid: wid == "w1", end=lambda wid: not ended.append(wid))
    env.fs._accounts = acc
    return acc


def login_expired(env):
    env.logs.write("w1", [failed_call(datetime.now().replace(microsecond=0), "Please run /login", "authentication_failed")])


def test_an_expired_login_goes_to_the_other_account_without_failing(env):
    with_accounts(env)
    f = created(env)
    login_expired(env)
    assert card(env, f)["status"] == "working"
    assert env.fs.switch_accounts() == [f["id"]]
    c = card(env, f)
    assert c["worker_id"] == "w2" and "failed" not in history(c)


def test_an_expired_login_with_no_other_account_fails_and_still_moves_when_one_is_free(env):
    acc = with_accounts(env)
    acc.free = None
    f = created(env)
    login_expired(env)
    assert env.fs.switch_accounts() == []
    env.fs.retry_api_errors(datetime.now() + timedelta(minutes=2))
    c = card(env, f)
    assert (c["status"], c["api_error"]["kind"], c["api_error"]["text"]) == ("failed", "final", "Please run /login")
    acc.free = "Conta 2"
    assert env.fs.switch_accounts() == [f["id"]]
    assert card(env, f)["status"] == "working" and "api_error" not in card(env, f)


# ---- «Ask the worker»
def answer(env, f, n=1):
    (env.root / "features" / f["id"] / "qa" / f"{n}.md").write_text("Because.", encoding="utf-8")


def asked(env):
    f = created(env)
    finish_stage(env.fs, env.fake, env.root, f["id"], "spec.md")
    env.fs.ask(f["id"], "why?")
    return f


def test_a_question_is_asked_again_and_then_fails(env):
    f, at = asked(env), AT
    before = history(env.fs._load()[0])
    for n, wait in enumerate((60, 300, 900), 2):
        fail_worker(env, f"w{n}", at)
        q = card(env, f)["qa"][0]
        assert (q["status"], q["api_wait"]["n"]) == ("working", n - 1)
        assert env.fs.retry_api_errors(after(wait - 1, at)) == []
        assert env.fs.retry_api_errors(after(wait, at)) == [f"{f['id']}#1"]
        assert "why?" in env.fake.calls[-1]["task"] and env.events.index(f"stop w{n}") < env.events.index(f"launch w{n + 1}")
        at = after(wait + 30, at)
    fail_worker(env, "w5", at)
    c = card(env, f)
    q = c["qa"][0]
    assert q["status"] == "failed" and q["api_error"] == {"worker": "w5", "text": LOST, "kind": "exhausted"} and "api_wait" not in q
    assert c["status"] == "awaiting" and history(c) == before and "api_retries" not in c


def test_a_question_with_a_final_error_fails_with_the_reason(env):
    f = asked(env)
    env.logs.write("w2", [failed_call(text="No credit left", error="billing_error")])
    q = card(env, f)["qa"][0]
    assert q["status"] == "failed" and (q["api_error"]["kind"], q["api_error"]["text"]) == ("final", "No credit left")


def test_a_question_with_background_work_is_neither_failed_nor_asked_again(env):
    f = asked(env)
    fail_worker(env, "w2")
    env.background.add("w2")
    n = len(env.fake.calls)
    assert env.fs.retry_api_errors(after(3600)) == [] and len(env.fake.calls) == n
    q = card(env, f)["qa"][0]
    assert q["status"] == "working" and "api_wait" not in q and "stop w2" not in env.events
    env.background.clear()
    assert env.fs.retry_api_errors(after(3610)) == [f"{f['id']}#1"]


@pytest.mark.parametrize("moved", ["answered", "busy"])
def test_a_question_that_moved_on_is_not_asked_again(env, moved):
    f = asked(env)
    fail_worker(env, "w2")
    assert "api_wait" in card(env, f)["qa"][0]
    n = len(env.fake.calls)
    if moved == "answered":
        answer(env, f)
    else:
        env.busy.add("w2")
    assert env.fs.retry_api_errors(after(60)) == [] and len(env.fake.calls) == n
    q = env.fs._load()[0]["qa"][0]
    assert q["status"] == ("answered" if moved == "answered" else "working") and "api_wait" not in q


def test_a_question_waits_while_sessions_cannot_be_read(env):
    f = asked(env)
    fail_worker(env, "w2")
    env.fs._live_known = lambda: False
    assert card(env, f)["qa"][0]["status"] == "working" and env.fs.retry_api_errors(after(600)) == []


def test_a_question_that_cannot_be_asked_again_says_why(env):
    f = asked(env)
    fail_worker(env, "w2")

    def broken(*a, **k):
        raise RuntimeError("no claude")

    env.fs._launch = broken
    assert env.fs.retry_api_errors(after(60)) == []
    q = card(env, f)["qa"][0]
    assert q["status"] == "failed" and q["api_error"] == {"worker": "w2", "text": "no claude", "kind": "launch"}


def test_a_question_asked_again_has_a_moment_to_appear_in_the_list(env):
    f = asked(env)
    fail_worker(env, "w2")
    env.fs.retry_api_errors(after(60))
    env.fs._grace = 60
    data = env.fs._load()
    data[0]["qa"][0]["at"] = AT.isoformat()                           # asked long ago, launched again just now
    env.fs._save(data)
    assert card(env, f)["qa"][0]["status"] == "working"


def test_a_question_about_a_closed_request_is_asked_again_too(env):
    f = asked(env)
    data = env.fs._load()
    data[0]["status"] = "done"
    env.fs._save(data)
    fail_worker(env, "w2")
    assert env.fs.retry_api_errors(after(60)) == [f"{f['id']}#1"]


def test_without_a_reader_nothing_changes(env):
    fs = Features(env.root / "other", env.launch, env.fake.is_active)
    f = fs.create("Alfa", "Login", "x", None)
    assert fs.retry_api_errors(after(60)) == [] and fs.api_retry_due() is False
    env.fake.active.clear()
    assert next(x for x in fs.list() if x["id"] == f["id"])["status"] == "failed"


def test_the_old_error_does_not_fail_a_phase_that_just_went_on_in_the_same_session(env):
    """Another account took the session after an expired login: until it writes something, its log still ends in the old error."""
    lost = ["w1"]
    acc = SimpleNamespace(other=lambda wid: "Conta 2", lost_login=lambda wid: wid in lost, end=lambda wid: True)

    def resume(wid, *a, **kw):
        lost.clear()                                             # the account it left is no longer its account
        return {"id": wid, "name": "same"}

    fs = Features(env.root, env.launch, env.fake.is_active, **env.kw, accounts=acc, resume=resume, grace_s=60)
    f = fs.create("Alfa", "Login", "x", None)
    fail_worker(env, "w1", datetime.now() - timedelta(seconds=30), text="Not logged in", error="authentication_failed")
    assert fs.switch_accounts() == [f["id"]]
    c = next(x for x in fs.list() if x["id"] == f["id"])
    assert "worker continued" in history(c) and (c["status"], c["worker_id"]) == ("working", "w1")
    assert "stop w1" not in env.events and "api_error" not in c and "api_wait" not in c
