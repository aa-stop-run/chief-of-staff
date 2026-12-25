"""The validation of the concept and of the plan waits for its model like the other phases: for a server that is off, or a free slot."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief  # noqa: E402
from features import FeatureError, Features  # noqa: E402
from test_auto_review import REVIEW_OK, REVIEW_UNKNOWN, Fake  # noqa: E402
from test_modelsettings import env, health  # noqa: E402,F401
from test_modelsettings import world as real_world  # noqa: E402

pytestmark = pytest.mark.with_concept
DOWN = (False, ["qwen", "qwen-laptop"])
# (validation, what the phase writes, what the validation writes, request type)
CONCEPT = ("concept-validation", "concept.md", "concept-review.md", "feature")
PLAN = ("plan-validation", "plan.md", "plan-review.md", "fix")
both = pytest.mark.parametrize("case", [CONCEPT, PLAN], ids=lambda c: c[0])
blocked_by = pytest.mark.parametrize("why", ["servers off", "no slot"])


def world(tmp, table, phases, cap=1, limit=None):
    """The real `Features`; `phases` run on qwen and `table` says what a profile resolves to. `calls`: (label, model) launched."""
    calls, fake = [], Fake()

    def launch(project, task, model, dirs, label=None, **kw):
        calls.append((label, model))
        return fake.launch(project, task, model, dirs, label=label)

    def route(step, m="", kind=""):
        return ("qwen" if step.get("phase") in phases else (m or None)), None
    fs = Features(tmp, launch, fake.is_active, auto_review=True, route_step=route, limit=limit,
                  slots={"qwen": cap, "qwen-laptop": 1}.get, resolve=lambda m: table.get(m, (m, [])))
    return fs, fake, calls


def get(fs, fid):
    return next(x for x in fs.list() if x["id"] == fid)


def end(fs, fake, tmp, fid, artifact, text="# ok"):
    """The request's own worker writes its file and stops (whatever else is running)."""
    fake.active.discard(get(fs, fid)["worker_id"])
    folder = Path(tmp) / "features" / fid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / artifact).write_text(text, encoding="utf-8")
    return get(fs, fid)


def upto(fs, fake, tmp, case, title="One", **kw):
    """A request whose concept (or plan) has just been written: its validation starts, or waits."""
    _, artifact, _, kind = case
    fid = fs.create("Alfa", title, "x", None, kind=kind, **kw)["id"]
    if kind == "fix":
        end(fs, fake, tmp, fid, "spec.md")
        if get(fs, fid)["stage"] == "spec":
            fs.approve(fid)
    return end(fs, fake, tmp, fid, artifact)


def events(f, name):
    return [h for h in f["history"] if h["event"] == name]


def validators(calls):
    return [c for c in calls if "validate" in c[0]]


def waits(f, case):
    return f["status"] == "working" and (f.get("queued") or {}).get("stage") == case[0]


@both
def test_servers_off_the_validation_waits(tmp_path, case):
    fs, fake, calls = world(tmp_path, {"qwen": DOWN}, {case[0]})
    f = upto(fs, fake, tmp_path, case)
    assert waits(f, case) and f["queued"]["down"] == ["qwen", "qwen-laptop"] and not validators(calls)
    assert fs.start_queued() == [] and fs.start_queued() == []
    f, parent = get(fs, f["id"]), case[0].split("-")[0]
    assert not events(f, f"{parent} validation failed")
    assert [(h["stage"], h["note"]) for h in events(f, "model unavailable")] == [(parent, "qwen, qwen-laptop unavailable → waiting")]


@both
def test_it_starts_the_validator_once(tmp_path, case):
    table = {"qwen": DOWN}
    fs, fake, calls = world(tmp_path, table, {case[0]})
    f = upto(fs, fake, tmp_path, case)
    before = len(calls)
    table.clear()
    assert fs.start_queued() == [f["id"]] and fs.start_queued() == []
    assert len(calls) == before + 1 and len(validators(calls)) == 1 and calls[-1][1] == "qwen"      # the phase itself is not repeated
    f = get(fs, f["id"])
    assert f["status"] == "working" and "queued" not in f and f["profile"] == "qwen"
    f = end(fs, fake, tmp_path, f["id"], case[2], REVIEW_OK)
    assert f["status"] == "awaiting" and events(f, f"{case[0].split('-')[0]} validated")


@both
def test_no_free_slot_waits_in_arrival_order(tmp_path, case):
    fs, fake, calls = world(tmp_path, {}, {case[0], "build"})
    c = upto(fs, fake, tmp_path, PLAN, "Three")                    # validated first, so that it asks for its implementation last
    end(fs, fake, tmp_path, c["id"], PLAN[2], REVIEW_OK)
    a, b = (upto(fs, fake, tmp_path, case, t) for t in ("One", "Two"))
    fs.approve(c["id"])
    assert a["profile"] == "qwen" and waits(b, case) and get(fs, c["id"])["queued"]["stage"] == "build"
    assert fs.start_queued() == []
    end(fs, fake, tmp_path, a["id"], case[2], REVIEW_OK)
    assert fs.start_queued() == [b["id"]] and "validate" in calls[-1][0]
    assert get(fs, c["id"])["queued"]["model"] == "qwen"


# ---------------------------------------------------------------- the other ways a validation starts
def block(why, table, fs, fake, tmp, case):
    """From now on qwen cannot take the request: its servers are off, or another request is on it (or ahead for it)."""
    if why == "servers off":
        table["qwen"] = DOWN
        return None
    return upto(fs, fake, tmp, case, "Other")["id"]


def unblock(other, table, fs, fake, tmp, case, fid):
    assert fid not in fs.start_queued()                    # still off, or it is the other request's turn
    if other:
        end(fs, fake, tmp, other, case[2], REVIEW_OK)
    table.clear()
    assert fs.start_queued() == [fid]


@blocked_by
@both
def test_a_retry_without_verdict_waits(tmp_path, case, why):
    table = {}
    fs, fake, calls = world(tmp_path, table, {case[0]})
    fid = upto(fs, fake, tmp_path, case)["id"]
    other = block(why, table, fs, fake, tmp_path, case)
    f = end(fs, fake, tmp_path, fid, case[2], REVIEW_UNKNOWN)
    assert waits(f, case)
    rounds = dict(f["rounds"])
    assert [n for k, n in rounds.items() if k.endswith(":unknown")] == [1]
    unblock(other, table, fs, fake, tmp_path, case, fid)
    assert get(fs, fid)["rounds"] == rounds and "validate" in calls[-1][0]


@blocked_by
@both
def test_a_resume_after_a_limit_waits(tmp_path, case, why):
    table, limited = {}, {}
    fs, fake, calls = world(tmp_path, table, {case[0]}, limit=limited.get)
    f = upto(fs, fake, tmp_path, case)
    past = (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
    limited[f["worker_id"]] = {"resume_at": past, "kind": "session"}
    assert get(fs, f["id"])["paused"]
    other = block(why, table, fs, fake, tmp_path, case)
    fs.auto_resume()
    f = get(fs, f["id"])
    assert waits(f, case) and f["limit_resumes"] == 1 and not events(f, "resume failed")
    unblock(other, table, fs, fake, tmp_path, case, f["id"])
    assert get(fs, f["id"])["limit_resumes"] == 1 and "validate" in calls[-1][0]


@blocked_by
@both
def test_try_again_waits(tmp_path, case, why):
    table = {}
    fs, fake, calls = world(tmp_path, table, {case[0]})
    f = upto(fs, fake, tmp_path, case)
    fake.active.discard(f["worker_id"])                    # the validator dies without writing its file
    assert get(fs, f["id"])["status"] == "failed"
    other = block(why, table, fs, fake, tmp_path, case)
    try:
        fs.retry(f["id"])
    except FeatureError as e:
        pytest.fail(f"it was refused instead of waiting: {e}")
    assert waits(get(fs, f["id"]), case)
    unblock(other, table, fs, fake, tmp_path, case, f["id"])
    assert "validate" in calls[-1][0]


# ---------------------------------------------------------------- while it waits
@both
@pytest.mark.parametrize("autopilot", [False, True])
def test_waiting_is_not_a_decision(tmp_path, case, autopilot):
    fs, fake, _ = world(tmp_path, {"qwen": DOWN}, {case[0]})
    f = upto(fs, fake, tmp_path, case, autopilot=autopilot)
    (tmp_path / "features" / f["id"] / "questions.json").write_text("[]", encoding="utf-8")
    assert waits(f, case)
    with pytest.raises(FeatureError, match="working"):
        fs.approve(f["id"])
    fs.start_queued()
    f = get(fs, f["id"])
    assert waits(f, case) and f["stage"] == case[0].split("-")[0]
    assert not [h for h in events(f, "approved automatically") if h["stage"] == f["stage"]]


@both
def test_the_choice_on_the_card_moves_the_validation(tmp_path, case):
    fs, fake, calls = world(tmp_path, {"qwen": DOWN}, {case[0]})
    f = upto(fs, fake, tmp_path, case)
    fs.set_phase_models(f["id"], {case[0]: "opus"})
    assert fs.start_queued() == [f["id"]]
    assert calls[-1][1] == "opus" and "validate" in calls[-1][0]
    f = get(fs, f["id"])
    assert "queued" not in f and "profile" not in f


@both
def test_cancelled_while_waiting_never_starts(tmp_path, case):
    table = {"qwen": DOWN}
    fs, fake, calls = world(tmp_path, table, {case[0]})
    f = upto(fs, fake, tmp_path, case)
    assert waits(f, case)
    before = list(calls)
    fs.cancel(f["id"])
    table.clear()
    assert fs.start_queued() == [] and calls == before
    f = get(fs, f["id"])
    assert f["status"] == "cancelled" and "queued" not in f


@both
def test_the_wait_survives_a_restart(tmp_path, case):
    fs, fake, _ = world(tmp_path, {"qwen": DOWN}, {case[0]})
    fid = upto(fs, fake, tmp_path, case)["id"]
    again, _, calls = world(tmp_path, {}, {case[0]})       # another process on the same data
    assert waits(get(again, fid), case)
    assert again.start_queued() == [fid]
    assert len(calls) == 1 and "validate" in calls[0][0]


@both
def test_moving_to_another_profile_is_in_the_history(tmp_path, case):
    fs, fake, calls = world(tmp_path, {"qwen": ("qwen-laptop", ["qwen"])}, {case[0]})
    f = upto(fs, fake, tmp_path, case)
    assert calls[-1][1] == "qwen-laptop" and f["profile"] == "qwen-laptop"
    assert [h["note"] for h in events(f, "model unavailable")] == ["qwen unavailable → qwen-laptop"]


@both
def test_a_launch_failure_after_waiting_is_yours(tmp_path, case):
    table, parent = {"qwen": DOWN}, case[0].split("-")[0]
    fs, fake, _ = world(tmp_path, table, {case[0]})
    f = upto(fs, fake, tmp_path, case)
    assert waits(f, case)

    def broken(*a, **k):
        raise RuntimeError("the settings file is missing")
    fs._launch = broken
    table.clear()
    assert fs.start_queued() == []
    f = get(fs, f["id"])
    state = f["cv" if parent == "concept" else "pv"]
    assert f["status"] == "awaiting" and "queued" not in f and state["checking"] is False
    assert ["settings file is missing" in h["note"] for h in events(f, f"{parent} validation failed")] == [True]


@both
def test_waiting_keeps_rounds_feedback_and_the_old_review(tmp_path, case):
    table, parent = {}, case[0].split("-")[0]
    fs, fake, _ = world(tmp_path, table, {case[0]})
    fid = upto(fs, fake, tmp_path, case)["id"]
    end(fs, fake, tmp_path, fid, case[2], REVIEW_OK)
    fs.revise(fid, "change X")
    table["qwen"] = DOWN
    f = end(fs, fake, tmp_path, fid, case[1])
    folder, old = tmp_path / "features" / fid, f"{Path(case[2]).stem}.v1.md"
    assert waits(f, case) and f["feedback"] == {"stage": parent, "text": "change X"}
    assert (folder / case[2]).is_file() and not (folder / old).exists()
    rounds = dict(f["rounds"])
    table.clear()
    assert fs.start_queued() == [fid]
    f = get(fs, fid)
    assert not (folder / case[2]).exists() and (folder / old).is_file()
    assert f["rounds"] == rounds and f["feedback"]["text"] == "change X"


# ---------------------------------------------------------------- Settings, and a host without profiles
def test_settings_forecasts_use_the_validations_model(env, tmp_path):  # noqa: F811
    put, _ = env
    put(phase_models={"plan-validation": "qwen"}, anthropic_fallback=False)
    health(qwen=False, laptop=False)
    fs, fake, _ = real_world(tmp_path)
    f = upto(fs, fake, tmp_path / "state", PLAN)
    assert waits(f, PLAN)

    def moved(models):
        return [x["id"] for x in fs.queue_effect(chief.CFG, {**chief.CFG, "phase_models": models}, chief.profile_cached)]
    assert moved({"plan-validation": "opus"}) == [f["id"]]
    assert moved({"plan-validation": "qwen", "plan": "sonnet"}) == []
    assert [x["id"] for x in fs.waiting_on("qwen")] == [f["id"]]


@both
def test_without_profiles_nothing_changes(tmp_path, case):
    fake, models = Fake(), []

    def launch(project, task, model, dirs, label=None, **kw):
        models.append((label, model))
        return fake.launch(project, task, model, dirs, label=label)
    fs = Features(tmp_path, launch, fake.is_active, auto_review=True,
                  route_step=lambda step, m="", kind="": ("haiku" if step.get("phase") == case[0] else None, None))
    f = upto(fs, fake, tmp_path, case)
    assert f["status"] == "working" and "queued" not in f
    assert models[-1][1] == "haiku" and "validate" in models[-1][0]
