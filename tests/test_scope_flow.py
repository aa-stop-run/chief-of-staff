"""Scope check, start: a new request's first worker gets the earlier open requests of its project."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prompts_pt  # noqa: E402
import scope  # noqa: E402
from features import FeatureError, Features  # noqa: E402
from test_auto_review import REVIEW_OK, Fake, finish_stage  # noqa: E402


def _world(root, scope_check=lambda project: True, touched=lambda f: [], landed=None):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    fake = Fake()
    fake.stopped = []
    kw = {"landed": landed} if landed else {}
    fs = Features(root, fake.launch, fake.is_active, auto_review=True, scope_check=scope_check, touched=touched,
                  on_release=fake.stopped.append, **kw)
    return fs, fake


def test_a_new_request_with_an_earlier_one_open_gets_the_list_and_the_block(tmp_path):
    fs, fake = _world(tmp_path, touched=lambda f: ["gateway/proxy.py"])
    a = fs.create("LexIA", "B1 proxy", "x", None, kind="fix")
    b = fs.create("LexIA", "B1 proxy again", "y", None, kind="fix")
    assert "scope" not in a and b["scope"] == {"checking": True}
    text = (tmp_path / "features" / b["id"] / "open-requests.md").read_text(encoding="utf-8")
    assert a["id"] in text and "gateway/proxy.py" in text
    assert "scope.json" in fake.calls[-1]["task"] and "scope.json" not in fake.calls[0]["task"]


def test_nothing_changes_when_off_alone_or_excluded(tmp_path):
    off, fake = _world(tmp_path / "off", scope_check=lambda project: project != "LexIA")
    off.create("LexIA", "A", "x", None, kind="fix")
    b = off.create("LexIA", "B", "y", None, kind="fix")
    assert "scope" not in b and not (tmp_path / "off" / "features" / b["id"] / "open-requests.md").exists()
    on, _ = _world(tmp_path / "on")
    on.create("LexIA", "A", "x", None, kind="fix")
    c = on.create("LexIA", "C", "z", None, kind="analysis")
    assert "scope" not in c


def test_portuguese_requests_get_the_portuguese_block(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix", lang="pt")
    fs.create("LexIA", "B", "y", None, kind="fix", lang="pt")
    assert prompts_pt.SCOPE_BLOCK.split("{")[0][:40] in fake.calls[-1]["task"]


# ---- applying the decision ----
def _get(fs, fid):
    return next(x for x in fs.list() if x["id"] == fid)


def _decide(root, f, data):
    p = Path(root) / "features" / f["id"] / "scope.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def _awaiting_plan(fs, fake, root, title):
    """A fix waiting for the approval of its validated plan, with no questions."""
    x = fs.create("LexIA", title, "x", None, kind="fix")
    finish_stage(fs, fake, root, x["id"], "spec.md")
    fs.approve(x["id"])
    finish_stage(fs, fake, root, x["id"], "plan.md")
    finish_stage(fs, fake, root, x["id"], "plan-review.md", REVIEW_OK)
    (Path(root) / "features" / x["id"] / "questions.json").write_text("[]", encoding="utf-8")
    got = _get(fs, x["id"])
    assert got["status"] == "awaiting" and got["stage"] == "plan"
    return got


def _in_build(fs, fake, root, title):
    x = _awaiting_plan(fs, fake, root, title)
    fs.approve(x["id"])
    got = _get(fs, x["id"])
    assert got["stage"] == "build" and got["status"] == "working"
    return got


def test_same_with_x_awaiting_its_plan_revises_x_and_closes_the_new_one(tmp_path):
    fs, fake = _world(tmp_path)
    x = _awaiting_plan(fs, fake, tmp_path, "B1")
    n = fs.create("LexIA", "B1 bis", "add the alert", None, kind="fix")
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "same B1"})
    x2, n2 = _get(fs, x["id"]), _get(fs, n["id"])
    assert n2["status"] == "cancelled" and n2["joined_into"] == x["id"] and fake.stopped[-1] == n["worker_id"]
    assert n2["closed"] and n2["scope"]["checking"] is False
    assert x2["status"] == "working" and "add the alert" in x2["desc"] and "add the alert" in fake.calls[-1]["task"]
    assert any(h["event"] == "changes requested" and h["note"] == f"scope added by {n['id']}" for h in x2["history"])
    assert any(h["event"] == "scope added" and h["note"] == n["id"] for h in x2["history"])
    assert any(h["event"] == "joined into" and h["note"] == x["id"] for h in n2["history"])
    assert not x2.get("pending_additions")


def test_same_with_x_working_stores_the_addition(tmp_path):
    fs, fake = _world(tmp_path)
    x = fs.create("LexIA", "B1", "x", None, kind="fix")
    n = fs.create("LexIA", "B1 bis", "add the alert", None, kind="fix")
    calls = len(fake.calls)
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    x2 = _get(fs, x["id"])
    assert x2["pending_additions"] and "add the alert" in x2["pending_additions"][0] and "add the alert" in x2["desc"]
    assert _get(fs, n["id"])["joined_into"] == x["id"] and len(fake.calls) == calls


def test_an_addition_that_does_not_fit_in_the_description_holds_instead(tmp_path):
    fs, fake = _world(tmp_path)
    x = fs.create("LexIA", "B1", "a" * 3990, None, kind="fix")
    n = fs.create("LexIA", "B1 bis", "add the alert", None, kind="fix")
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    x2, n2 = _get(fs, x["id"]), _get(fs, n["id"])
    assert x2["desc"] == "a" * 3990 and not x2.get("pending_additions")          # nothing of what was asked is lost
    assert n2["held"] and n2["follows"] == [x["id"]] and not n2.get("joined_into")


def test_an_addition_to_a_request_that_waits_for_its_model_is_not_applied_twice(tmp_path):
    fs, fake = _world(tmp_path)
    x = fs.create("LexIA", "B1", "x", None, kind="fix")
    n = fs.create("LexIA", "B1 bis", "add the alert", None, kind="fix")
    _set(fs, x["id"], queued={"model": "qwen", "stage": x["stage"]})
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    x2 = _get(fs, x["id"])
    assert "add the alert" in x2["desc"] and not x2.get("pending_additions")      # its launch reads the description


def test_a_split_plan_is_not_divided_without_what_was_added(tmp_path, monkeypatch):
    fs, fake = _world(tmp_path)
    x = _awaiting_plan(fs, fake, tmp_path, "B1")
    _store_addition(fs, x["id"])
    monkeypatch.setattr(fs, "_split_decision", lambda f: {"action": "fan_out", "split": {}})
    with pytest.raises(FeatureError, match="ask for changes"):
        fs.approve(x["id"])
    assert _get(fs, x["id"])["pending_additions"]


def test_a_request_that_was_divided_has_landed_only_with_its_parts(tmp_path):
    gone = set()
    fs, fake = _world(tmp_path, landed=lambda f: f["id"] in gone)
    x, n = _held_behind(fs, tmp_path)
    p1, p2 = (fs.create("LexIA", t, "p", None, kind="analysis") for t in ("P1", "P2"))
    split = {"tasks": [{"part_id": p1["id"]}, {"part_id": p2["id"]}], "integration": ""}
    _set(fs, x["id"], status="done", split=split)
    gone.add(x["id"])                                          # it never had a branch of its own
    assert fs._release_scope_held() == []
    i = fs.create("LexIA", "I", "i", None, kind="analysis")
    _set(fs, x["id"], split={**split, "integration": i["id"]})
    assert fs._release_scope_held() == []
    _set(fs, i["id"], status="done")
    gone.add(i["id"])
    assert fs._release_scope_held() == [n["id"]]


def test_a_changed_type_is_not_checked_any_more(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    fake.active.discard(n["worker_id"])
    assert _get(fs, n["id"])["status"] == "failed"
    fs.set_kind(n["id"], "analysis")
    assert "scope" not in _get(fs, n["id"]) and "scope.json" not in fake.calls[-1]["task"]


def test_an_invalid_file_of_an_idle_worker_does_not_wait_forever(tmp_path):
    """A `--bg` session stays open after its last message: idle, not gone."""
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, "```json {} ```")
    fs._is_busy = lambda wid: False
    n2 = _get(fs, n["id"])
    assert n2["scope"]["decision"] == "independent" and n["worker_id"] in fake.stopped


def test_a_decision_with_a_byte_order_mark_is_read(tmp_path):
    (tmp_path / "scope.json").write_text('{"decision": "independent"}', encoding="utf-8-sig")
    assert scope.read_decision(tmp_path / "scope.json") == {"decision": "independent"}


def test_same_with_x_in_build_holds_instead(tmp_path):
    fs, fake = _world(tmp_path)
    x = _in_build(fs, fake, tmp_path, "B1")
    n = fs.create("LexIA", "B1 bis", "y", None, kind="fix")
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    n2 = _get(fs, n["id"])
    assert n2["held"] and n2["hold"] == "scope" and n2["follows"] == [x["id"]] and n2["status"] == "awaiting"
    assert n2["worker_id"] == "" and fake.stopped[-1] == n["worker_id"] and n2["scope"]["checking"] is False
    assert any(h["event"] == "held" and h["note"] == f"waiting for {x['id']} to be integrated" for h in n2["history"])
    assert _get(fs, x["id"])["desc"] == "x" and not _get(fs, x["id"]).get("pending_additions")


def test_overlap_holds_behind_every_named_request(tmp_path):
    fs, fake = _world(tmp_path)
    a = fs.create("LexIA", "A", "x", None, kind="fix")
    b = fs.create("LexIA", "B", "y", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, {"decision": "overlap", "requests": [a["id"], b["id"]], "reason": "r"})
    n2 = _get(fs, n["id"])
    assert n2["held"] and n2["hold"] == "scope" and n2["follows"] == [a["id"], b["id"]] and n2["status"] == "awaiting"
    with pytest.raises(FeatureError, match="to be integrated"):
        fs.approve(n["id"])


def test_a_scope_hold_is_not_released_by_the_split_ticker(tmp_path):
    fs, fake = _world(tmp_path)
    a = fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, {"decision": "overlap", "requests": [a["id"]], "reason": "r"})
    calls = len(fake.calls)
    _get(fs, n["id"])
    fs.release_held()
    assert _get(fs, n["id"])["held"] and len(fake.calls) == calls


@pytest.mark.parametrize("decision", [{"decision": "same", "request": "ghost"}, "garbage"])
def test_an_invalid_decision_relaunches_as_independent(tmp_path, decision):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, decision)
    fake.active.discard(n["worker_id"])                       # it ended after writing it
    n2 = _get(fs, n["id"])
    assert n2["scope"] == {"checking": False, "decision": "independent"} and n2["status"] == "working"
    assert n2["worker_id"] != n["worker_id"] and n["worker_id"] in fake.stopped
    task = fake.calls[-1]["task"]
    assert "scope already checked: independent" in task and "scope.json" not in task
    assert any(h["event"] == "scope checked" and h["note"] == "independent" for h in n2["history"])


def test_independent_leaves_the_worker_running(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    calls = len(fake.calls)
    _decide(tmp_path, n, {"decision": "independent"})
    n2 = _get(fs, n["id"])
    assert n2["scope"] == {"checking": False, "decision": "independent"} and n2["worker_id"] == n["worker_id"]
    assert len(fake.calls) == calls and not fake.stopped


def test_x_cancelled_before_the_decision_is_applied_counts_as_independent(tmp_path):
    fs, fake = _world(tmp_path)
    x = fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    fs.cancel(x["id"])
    n2 = _get(fs, n["id"])
    assert n2["scope"]["decision"] == "independent" and n2["status"] == "working" and not n2.get("joined_into")
    assert "scope already checked: independent" in fake.calls[-1]["task"]


def test_no_scope_file_but_the_artifact_written_goes_on_as_independent(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    calls = len(fake.calls)
    n2 = finish_stage(fs, fake, tmp_path, n["id"], "spec.md")
    assert n2["status"] == "awaiting" and n2["scope"] == {"checking": False, "decision": "independent"}
    assert len(fake.calls) == calls


def test_still_running_without_a_scope_file_changes_nothing(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    assert _get(fs, n["id"])["scope"] == {"checking": True}


def test_a_fresh_instance_applies_a_decision_left_before_a_restart(tmp_path):
    fs, fake = _world(tmp_path)
    x = fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    again = Features(tmp_path, fake.launch, fake.is_active, auto_review=True, scope_check=lambda project: True, on_release=fake.stopped.append)
    n2 = next(f for f in again.list() if f["id"] == n["id"])
    assert n2["status"] == "cancelled" and n2["joined_into"] == x["id"]


def test_a_scope_held_request_cannot_change_kind_nor_be_approved(tmp_path):
    fs, fake = _world(tmp_path)
    a = fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, {"decision": "overlap", "requests": [a["id"]], "reason": "r"})
    _get(fs, n["id"])
    calls = len(fake.calls)
    with pytest.raises(FeatureError, match=f"waiting for {a['id']} to be integrated"):
        fs.set_kind(n["id"], "feature")
    with pytest.raises(FeatureError, match=f"waiting for {a['id']} to be integrated"):
        fs.approve(n["id"])
    n2 = _get(fs, n["id"])
    assert len(fake.calls) == calls and n2["held"] and n2["kind"] == "fix"


def test_an_invalid_file_waits_while_the_worker_is_active(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(tmp_path, n, '{"decision": "sa')                 # half written
    calls = len(fake.calls)
    assert _get(fs, n["id"])["scope"] == {"checking": True} and len(fake.calls) == calls
    fake.active.discard(n["worker_id"])
    n2 = _get(fs, n["id"])
    assert n2["scope"] == {"checking": False, "decision": "independent"} and len(fake.calls) == calls + 1
    assert "scope already checked: independent" in fake.calls[-1]["task"]


def _x_working_with_addition(fs, fake, root, autopilot=False):
    x = fs.create("LexIA", "B1", "x", None, kind="fix", autopilot=autopilot)
    n = fs.create("LexIA", "B1 bis", "add the alert", None, kind="fix")
    _decide(root, n, {"decision": "same", "request": x["id"], "reason": "r"})
    assert _get(fs, x["id"])["pending_additions"]
    return x


def _finish_x(fs, fake, root, x):
    """X's own worker ends (the fake only ends the last launched one) and the artifact appears."""
    fake.active.discard(_get(fs, x["id"])["worker_id"])
    return finish_stage(fs, fake, root, x["id"], _first_art(fs, x))


def test_a_stored_addition_is_applied_when_x_finishes_without_questions(tmp_path):
    fs, fake = _world(tmp_path)
    x = _x_working_with_addition(fs, fake, tmp_path, autopilot=True)
    (tmp_path / "features" / x["id"]).mkdir(parents=True, exist_ok=True)
    (tmp_path / "features" / x["id"] / "questions.json").write_text("[]", encoding="utf-8")
    n_calls = len(fake.calls)
    got = _finish_x(fs, fake, tmp_path, x)
    assert got["status"] == "working" and got["stage"] == x["stage"] and len(fake.calls) == n_calls + 1
    assert "add the alert" in fake.calls[-1]["task"] and not got.get("pending_additions")
    assert any(h["event"] == "changes requested" and h["note"] == "scope added" for h in got["history"])
    assert not any(h["event"] == "approved automatically" for h in got["history"])


def _first_art(fs, x):
    from features import ARTIFACT
    return ARTIFACT[_get(fs, x["id"])["stage"]]


def test_with_open_questions_the_addition_waits_and_goes_with_the_users_answer(tmp_path):
    fs, fake = _world(tmp_path)
    x = _x_working_with_addition(fs, fake, tmp_path)
    q = [{"id": "q1", "title": "T", "text": "?", "options": [{"label": "A", "recommended": True}, {"label": "B"}]}]
    (tmp_path / "features" / x["id"]).mkdir(parents=True, exist_ok=True)
    (tmp_path / "features" / x["id"] / "questions.json").write_text(json.dumps(q), encoding="utf-8")
    got = _finish_x(fs, fake, tmp_path, x)
    assert got["status"] == "awaiting" and got["pending_additions"]
    fs.revise(x["id"], "answer A")
    task = fake.calls[-1]["task"]
    assert "answer A" in task and "add the alert" in task and not _get(fs, x["id"]).get("pending_additions")


def test_a_missing_questions_file_keeps_the_addition_stored(tmp_path):
    fs, fake = _world(tmp_path)
    x = _x_working_with_addition(fs, fake, tmp_path)
    got = _finish_x(fs, fake, tmp_path, x)
    assert got["status"] == "awaiting" and got["pending_additions"]


def test_try_again_carries_the_addition(tmp_path):
    fs, fake = _world(tmp_path)
    x = _x_working_with_addition(fs, fake, tmp_path)
    fake.active.clear()                                  # the worker is gone and left nothing
    assert _get(fs, x["id"])["status"] == "failed"
    fs.retry(x["id"])
    assert "add the alert" in fake.calls[-1]["task"] and not _get(fs, x["id"]).get("pending_additions")


def test_approving_clears_the_additions_the_description_already_carries(tmp_path):
    fs, fake = _world(tmp_path)
    x = _x_working_with_addition(fs, fake, tmp_path)
    got = _finish_x(fs, fake, tmp_path, x)
    assert got["status"] == "awaiting"
    fs.approve(x["id"])
    got = _get(fs, x["id"])
    assert not got.get("pending_additions")
    assert any(h["event"] == "scope added" and h["note"] == "carried in the description" for h in got["history"])


def _store_addition(fs, fid, text="Added by request «B2» (f-x): do more"):
    with fs._lock:
        data = fs._load()
        next(f for f in data if f["id"] == fid)["pending_additions"] = [text]
        fs._save(data)


@pytest.mark.with_concept
def test_an_addition_stored_while_the_concept_is_validated_is_applied_after_the_check(tmp_path):
    from test_concept_flow import CONCEPT
    fs, fake = _world(tmp_path)
    x = fs.create("LexIA", "F1", "x", None, kind="feature")
    assert x["stage"] == "concept"
    finish_stage(fs, fake, tmp_path, x["id"], "concept.md", CONCEPT)          # its validation is now running
    assert _get(fs, x["id"])["cv"]["checking"] is True
    _store_addition(fs, x["id"])
    (tmp_path / "features" / x["id"] / "questions.json").write_text("[]", encoding="utf-8")
    got = finish_stage(fs, fake, tmp_path, x["id"], "concept-review.md", REVIEW_OK)
    assert got["status"] == "working" and got["stage"] == "concept"
    assert not (got.get("cv") or {}).get("checking") and not (got.get("pv") or {}).get("checking")
    assert "do more" in fake.calls[-1]["task"] and not got.get("pending_additions")
    assert any(h["event"] == "changes requested" and h["note"] == "scope added" for h in got["history"])


def test_a_code_review_that_ends_never_relaunches_with_the_addition(tmp_path):
    fs, fake = _world(tmp_path)
    x = _in_build(fs, fake, tmp_path, "B1")
    (tmp_path / "features" / x["id"] / "work").mkdir(parents=True, exist_ok=True)
    finish_stage(fs, fake, tmp_path, x["id"], "report.md", "## Execution status\nEXECUTED AND VERIFIED\n")
    _store_addition(fs, x["id"])
    (tmp_path / "features" / x["id"] / "questions.json").write_text("[]", encoding="utf-8")
    calls = len(fake.calls)
    got = finish_stage(fs, fake, tmp_path, x["id"], "review.md", REVIEW_OK)
    assert all("do more" not in c["task"] for c in fake.calls[calls:])
    assert got["stage"] == "review" and got.get("pending_additions")


# ---- release, «start now», «recreate as independent» ----
def _held_behind(fs, root, x_title="X"):
    x = fs.create("LexIA", x_title, "x", None, kind="fix")
    n = fs.create("LexIA", "N", "z", None, kind="fix")
    _decide(root, n, {"decision": "overlap", "requests": [x["id"]], "reason": "r"})
    assert _get(fs, n["id"])["held"]
    return x, n


def _set(fs, fid, **kw):
    with fs._lock:
        data = fs._load()
        next(f for f in data if f["id"] == fid).update(kw)
        fs._save(data)


def test_a_held_request_starts_when_x_lands(tmp_path):
    landed = set()
    fs, fake = _world(tmp_path, landed=lambda f: f["id"] in landed)
    x, n = _held_behind(fs, tmp_path)
    assert fs._release_scope_held() == [] and _get(fs, n["id"])["held"]
    _set(fs, x["id"], status="done")                       # done, not integrated
    fs.release_held()
    assert _get(fs, n["id"])["held"]
    landed.add(x["id"])
    fs.release_held()
    n2 = _get(fs, n["id"])
    assert not n2.get("held") and not n2.get("hold") and (n2.get("scope") or {}).get("decision") != "overlap"
    assert n2["status"] == "working" and not n2.get("base") and n2["worker_id"]
    assert any(h["event"] == "held released" and h["note"] == x["id"] for h in n2["history"])


def test_cancelling_x_releases_failing_x_does_not(tmp_path):
    fs, fake = _world(tmp_path)
    x, n = _held_behind(fs, tmp_path)
    _set(fs, x["id"], status="failed")
    assert fs._release_scope_held() == [] and _get(fs, n["id"])["held"]
    _set(fs, x["id"], status="cancelled")
    assert fs._release_scope_held() == [n["id"]]
    assert _get(fs, n["id"])["status"] == "working"


def test_an_absent_x_counts_as_released(tmp_path):
    fs, fake = _world(tmp_path)
    x, n = _held_behind(fs, tmp_path)
    _set(fs, n["id"], follows=["gone-1"])
    assert fs._release_scope_held() == [n["id"]]


def test_start_now_releases_without_checking_again(tmp_path):
    fs, fake = _world(tmp_path)
    x, n = _held_behind(fs, tmp_path)
    got = fs.start_now(n["id"])
    assert not got.get("held") and got["scope_skip"] is True and got["status"] == "working"
    assert any(h["event"] == "started without waiting" for h in got["history"])
    assert not (got.get("scope") or {}).get("checking")
    with pytest.raises(FeatureError, match="not waiting for another one"):
        fs.start_now(x["id"])


def test_recreate_makes_an_independent_copy(tmp_path):
    fs, fake = _world(tmp_path)
    x = _awaiting_plan(fs, fake, tmp_path, "B1")
    n = fs.create("LexIA", "B1 bis", "y", None, kind="fix")
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    assert _get(fs, n["id"])["joined_into"] == x["id"]
    new = fs.recreate(n["id"])
    assert new["id"] != n["id"] and new["scope_skip"] is True
    assert (new["title"], new["desc"], new["kind"], new["project"]) == ("B1 bis", "y", "fix", "LexIA")
    assert "scope" not in new or not new["scope"].get("checking")
    assert any(h["event"] == "recreated as" and h["note"] == new["id"] for h in _get(fs, n["id"])["history"])
    with pytest.raises(FeatureError, match="not joined into another one"):
        fs.recreate(x["id"])


def test_release_rechecks_against_the_requests_open_then(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "Third", "t", None, kind="fix")             # earlier than N and still open at release time
    x, n = _held_behind(fs, tmp_path)
    _set(fs, x["id"], status="cancelled")
    assert fs._release_scope_held() == [n["id"]]
    fs.release_held()
    n2 = _get(fs, n["id"])
    assert n2["status"] == "working" and n2["scope"]["checking"] is True and n2["worker_id"]
    assert not (tmp_path / "features" / n["id"] / "scope.json").exists()


def test_recreate_twice_is_refused_and_carries_models_and_autopilot(tmp_path):
    fs, fake = _world(tmp_path)
    x = _awaiting_plan(fs, fake, tmp_path, "B1")
    n = fs.create("LexIA", "B1 bis", "y", None, kind="fix", autopilot=True)
    _set(fs, n["id"], phase_models={"plan": "opus"})
    _decide(tmp_path, n, {"decision": "same", "request": x["id"], "reason": "r"})
    assert _get(fs, n["id"])["joined_into"] == x["id"]
    new = fs.recreate(n["id"])
    assert new["phase_models"] == {"plan": "opus"} and new["autopilot"] is True
    count = len(fs.list())
    with pytest.raises(FeatureError, match=f"already recreated as {new['id']}"):
        fs.recreate(n["id"])
    assert len(fs.list()) == count
