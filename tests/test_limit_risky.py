"""A publication or promotion stopped by a usage limit fails at once and is never restarted by the Chief."""
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from features import FeatureError, Features  # noqa: E402
from test_api_retry import card, created, env, history, to_risky  # noqa: E402,F401
from test_auto_review import finish_stage  # noqa: E402
from test_limit_pause import AFTER, RESET_ISO  # noqa: E402
from test_release import PLAN  # noqa: E402

EVENT = "usage limit: not repeated, check what already ran"


def hit(env, wid, at=RESET_ISO, auto=False):
    env.limits[wid] = {"kind": "session", "auto": auto, "resume_at": at, "text": "Usage limit reached"}


@pytest.mark.parametrize("kind", ["ship", "release"])
@pytest.mark.parametrize("seen", [True, False])
def test_it_is_never_restarted_after_the_reset(env, kind, seen):
    resumed = []
    env.fs._resume = lambda *a, **k: resumed.append(a) or {"id": a[0], "name": "same"}
    f = to_risky(env, kind)
    n = len(env.fake.calls)
    hit(env, f["worker_id"])
    if seen:
        card(env, f)
    else:                                   # paused by the version before this one, and no refresh since
        data = env.fs._load()
        data[0]["paused"] = {"until": RESET_ISO, "kind": "session", "auto": False}
        env.fs._save(data)
    assert env.fs.auto_resume(AFTER) == [] and len(env.fake.calls) == n and resumed == []
    assert card(env, f)["status"] == "failed"


@pytest.mark.parametrize("kind", ["ship", "release"])
@pytest.mark.parametrize("at", [RESET_ISO, None])
@pytest.mark.parametrize("background", [True, False])
def test_it_fails_at_the_first_refresh_and_says_it_once(env, kind, at, background):
    f = to_risky(env, kind)
    w = f["worker_id"]
    hit(env, w, at)
    if background:
        env.background.add(w)
    for _ in range(3):
        c = card(env, f)
    assert c["status"] == "failed" and "paused" not in c
    until = c["api_error"].pop("until")
    assert c["api_error"] == {"worker": w, "text": "Usage limit reached", "kind": "limit"}
    if at:                                  # with its zone: a browser in another one must read the same moment
        assert datetime.fromisoformat(until).tzinfo and datetime.fromisoformat(until) == datetime.fromisoformat(at).astimezone()
    else:
        assert until is None
    assert history(c).count(EVENT) == 1 and history(c)[-1] == EVENT and f"stop {w}" not in env.events


def test_trying_again_never_runs_two(env):
    f = to_risky(env, "release")
    w, n = f["worker_id"], len(env.fake.calls)
    hit(env, w)
    card(env, f)
    env.busy.add(w)
    with pytest.raises(FeatureError, match="working again"):
        env.fs.retry(f["id"])
    assert len(env.fake.calls) == n
    env.busy.clear()
    env.fs.retry(f["id"])
    assert env.events.index(f"stop {w}") < env.events.index(f"launch w{n + 1}")
    c = card(env, f)
    assert c["status"] == "working" and "api_error" not in c


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_written_result_wins(env, when):
    f = to_risky(env, "release")
    w, result = f["worker_id"], env.root / "features" / f["id"] / "review.md"
    env.busy.add(w)
    if when == "before":
        result.write_text("## Promotion", encoding="utf-8")
        hit(env, w)
        assert card(env, f)["status"] == "working"
    else:
        hit(env, w)
        assert card(env, f)["status"] == "failed"
        result.write_text("## Promotion", encoding="utf-8")
    env.busy.clear()
    c = card(env, f)
    assert c["status"] == "awaiting" and "api_error" not in c and "paused" not in c


@pytest.mark.parametrize("kind,stage", [("ship", "build"), ("release", "plan"), ("release", "build")])
def test_the_other_phases_still_restart(env, kind, stage):
    f = created(env, kind=kind)
    if (kind, stage) == ("release", "build"):
        finish_stage(env.fs, env.fake, env.root, f["id"], "plan.md", PLAN)
        f = env.fs.approve(f["id"])
    hit(env, f["worker_id"])
    c = card(env, f)
    assert c["stage"] == stage and "paused" in c and env.fs.auto_resume(AFTER) == [f["id"]]


@pytest.mark.parametrize("mode", ["publish", "production"])
def test_the_mode_of_the_step_decides_not_the_type(env, mode):
    f = created(env, kind="release")                    # its «build» restarts after a limit in the built-in pipeline
    snapshot = env.root / "features" / f["id"] / "pipeline.json"
    pipe = json.loads(snapshot.read_text(encoding="utf-8"))
    steps = [{**s, "mode": mode} if s.get("phase") == "build" else s for s in pipe["steps"]]
    snapshot.write_text(json.dumps({**pipe, "steps": steps}), encoding="utf-8")
    env.fs = Features(env.root, env.launch, env.fake.is_active, **env.kw)          # the definition of a request is read once
    finish_stage(env.fs, env.fake, env.root, f["id"], "plan.md", PLAN)
    f, n = env.fs.approve(f["id"]), len(env.fake.calls)
    hit(env, f["worker_id"])
    c = card(env, f)
    assert (c["stage"], c["status"], history(c)[-1]) == ("build", "failed", EVENT)
    assert env.fs.auto_resume(AFTER) == [] and len(env.fake.calls) == n
