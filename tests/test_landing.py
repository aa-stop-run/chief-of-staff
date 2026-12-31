"""What is left to decide on a finished request: integrate its branch, install the project, or nothing (scripts/landing.py)."""
import pytest

import landing


def ev(event):
    return {"at": "2026-01-01T00:00:00+00:00", "stage": "review", "event": event, "note": ""}


def req(*events, committed=True, **kw):
    return {"id": "x-1", "kind": "fix", "status": "done", "path": "/p/alfa",
            "history": ([ev("committed")] if committed else []) + [ev(e) for e in events], **kw}


def fin(exists=True, merged=False, unpushed=False):
    return {"unpushed": unpushed, "branch": "feat/x-1", "exists": exists, "merged": merged, "into": "main", "worktree": True, "dirty": 0}


def test_a_committed_unmerged_branch_waits_to_be_integrated():
    old = req()
    del old["kind"]                      # requests from before the types existed are features
    assert landing.step(req(), fin(), True) == "integrate"
    assert landing.step(old, fin(), False) == "integrate"


@pytest.mark.parametrize("facts", [fin(merged=True), fin(exists=False), None])
def test_merged_by_hand_or_branch_gone_is_over(facts):
    assert landing.step(req(), facts, True) == ""


def test_a_rejected_push_keeps_the_integrate_step():
    f = req("integration failed", push_failed=True)
    assert landing.step(f, fin(merged=True, unpushed=True), True) == "integrate"
    assert landing.step(f, fin(merged=True), True) == ""                 # pushed by hand, or along with another request


def test_a_conflict_resolved_and_merged_by_hand_is_over():
    assert landing.step(req("integration failed"), fin(merged=True, unpushed=True), True) == ""


def test_only_a_rejected_push_is_remembered_until_it_works(tmp_path):
    from features import FeatureError
    results = [{"ok": False, "steps": [], "error": "conflict"}, {"ok": False, "steps": ["merged"], "error": "no", "push_failed": True},
               {"ok": False, "steps": [], "error": "the project changed"}, GOOD]
    fs, fid = finished(tmp_path)
    fs._integrator = lambda *a: results.pop(0)
    seen = []
    for _ in range(3):
        with pytest.raises(FeatureError):
            fs.integrate(fid, {})
        seen.append(bool(stored(fs, fid).get("push_failed")))
    assert seen == [False, True, True] and "push_failed" not in fs.integrate(fid, {})


def test_install_follows_only_when_the_project_can_be_installed():
    assert landing.step(req("integrated", landing="install"), fin(exists=False), True) == "install"
    assert landing.step(req("integrated", landing="install"), fin(exists=False), False) == ""


def test_a_branch_left_by_a_failed_clean_up_does_not_go_back_to_integrate():
    assert landing.step(req("integrated", "clean-up failed", landing="install"), fin(merged=True), True) == "install"


def test_closed_is_over():
    assert landing.step(req(landing="closed"), fin(), True) == ""


@pytest.mark.parametrize("f", [req(kind="analysis"), req(kind="ship"), req(kind="release"), req(status="cancelled"), req(status="awaiting"),
                               req(split={"tasks": []}), req(committed=False), req(path="")])
def test_what_never_lands(f):
    assert landing.candidate(f) is False
    assert landing.step(f, fin(), True) == ""


# ---- what Features remembers ----
GOOD = {"ok": True, "merged": True, "pushed": False, "steps": ["merged"], "error": ""}


def finished(tmp_path, result=GOOD, installable=True):
    from test_integrate import _done_request
    fs, fid = _done_request(tmp_path, lambda *a: result)
    fs._installable = lambda path: installable
    return fs, fid


def stored(fs, fid):
    return fs._get(fs._load(), fid)


def test_integrating_leaves_the_install_to_decide(tmp_path):
    fs, fid = finished(tmp_path)
    f = fs.integrate(fid, {})
    assert f["landing"] == "install" and isinstance(f["landed_at"], float)
    assert stored(fs, fid)["landing"] == "install"


def test_a_project_that_cannot_be_installed_is_over_once_integrated(tmp_path):
    fs, fid = finished(tmp_path, installable=False)
    assert fs.integrate(fid, {})["landing"] == "closed"


def test_the_constructor_takes_the_question_and_without_it_nothing_is_installable(tmp_path):
    from features import Features
    assert Features(tmp_path, None, None)._installable("/p/alfa") is False
    assert Features(tmp_path, None, None, installable=lambda p: p == "/p/alfa")._installable("/p/alfa") is True


def test_a_failed_integration_changes_no_step(tmp_path):
    from features import FeatureError
    fs, fid = finished(tmp_path, {"ok": False, "steps": [], "error": "conflict"})
    with pytest.raises(FeatureError):
        fs.integrate(fid, {})
    assert "landing" not in stored(fs, fid)


def test_the_user_ends_it_without_integrating(tmp_path):
    fs, fid = finished(tmp_path)
    f = fs.skip_landing(fid, "integrate")
    assert f["landing"] == "closed" and f["history"][-1]["event"] == "finished without integrating"


def test_the_user_ends_it_without_installing(tmp_path):
    fs, fid = finished(tmp_path)
    fs.integrate(fid, {})
    f = fs.skip_landing(fid, "install")
    assert f["landing"] == "closed" and f["history"][-1]["event"] == "finished without installing"


def test_only_the_step_that_is_missing_can_be_ended(tmp_path):
    from features import FeatureError
    fs, fid = finished(tmp_path)
    for step in ("install", "", "closed"):
        with pytest.raises(FeatureError):
            fs.skip_landing(fid, step)
    fs.integrate(fid, {})
    with pytest.raises(FeatureError):            # an old page still showing the integrate step
        fs.skip_landing(fid, "integrate")
    fs.skip_landing(fid, "install")
    with pytest.raises(FeatureError):
        fs.skip_landing(fid, "install")


def test_integrating_later_reopens_the_install(tmp_path):
    fs, fid = finished(tmp_path)
    fs.skip_landing(fid, "integrate")
    assert fs.integrate(fid, {})["landing"] == "install"


def test_one_install_closes_every_request_integrated_before_it(tmp_path):
    fs, fid = finished(tmp_path)
    base = stored(fs, fid)
    rows = [{**base, "id": i, "path": p, "landing": "install", "landed_at": float(at), "history": list(base["history"])}
            for i, p, at in (("a-1", "/p/alfa", 10), ("a-2", "/p/alfa", 30), ("b-1", "/p/beta", 10))]
    fs._save(rows)
    assert fs.installed("/p/alfa", 20.0) == 1
    by_id = {f["id"]: f for f in fs._load()}
    assert [by_id[i]["landing"] for i in ("a-1", "a-2", "b-1")] == ["closed", "install", "install"]
    assert by_id["a-1"]["history"][-1]["event"] == "installed" and by_id["b-1"]["history"][-1]["event"] != "installed"


# ---- how the verification of the install went, on the card ----
LAST = {"state": "verify-failed", "started": 20.0}


@pytest.mark.parametrize("last,state", [(LAST, "verify-failed"), ({**LAST, "state": "unfinished"}, "unfinished"), ({**LAST, "state": "failed"}, ""),
                                        ({**LAST, "state": "unknown"}, ""), ({**LAST, "state": "moved"}, ""),
                                        ({**LAST, "state": "unverified", "unchecked": True}, "unverified"), ({**LAST, "state": "unverified"}, ""),
                                        ({**LAST, "state": "unverified", "unchecked": True, "moved": True}, ""), ({"ok": False, "started": 20.0}, ""), (None, "")])
def test_the_card_carries_only_the_states_the_user_must_decide(last, state):
    assert landing.outcome(req(landing="install", landed_at=10.0), last) == state


def test_a_request_integrated_after_that_install_is_still_to_install():
    assert landing.outcome(req(landing="install", landed_at=20.0), LAST) == "verify-failed"
    assert landing.outcome(req(landing="install", landed_at=20.5), LAST) == ""
    assert landing.outcome(req(landing="closed", landed_at=1.0), LAST) == "" and landing.outcome(req(), LAST) == ""


@pytest.mark.parametrize("verified,event", [(None, "installed"), (True, "installed, verified"), (False, "installed, not verified"),
                                             ("default", "installed, services running (default verification); it does not prove that the application answers")])
def test_the_history_says_how_it_ended(tmp_path, verified, event):
    fs, fid = finished(tmp_path)
    at = fs.integrate(fid, {})["landed_at"]
    assert fs.installed("/p/alfa", at, verified) == 1
    assert stored(fs, fid)["history"][-1]["event"] == event


@pytest.mark.parametrize("outcome,event", [("verify-failed", "finished with the verification failed"), ("unfinished", "finished without completing the verification"),
                                           ("", "finished without installing"), ("anything", "finished without installing"),
                                           ("unverified", "finished without verification")])
def test_ending_it_anyway_says_how_the_verification_was(tmp_path, outcome, event):
    fs, fid = finished(tmp_path)
    fs.integrate(fid, {})
    f = fs.skip_landing(fid, "install", outcome)
    assert f["landing"] == "closed" and f["history"][-1]["event"] == event


@pytest.mark.parametrize("last,closes", [({"ok": True, "state": "verified"}, True), ({"ok": True, "state": "unverified"}, True),
                                         ({"ok": True, "state": "unverified", "unchecked": True}, False),
                                         ({"ok": True, "state": "unverified", "unchecked": True, "moved": True}, False),
                                         ({"ok": False, "state": "verify-failed"}, False), ({"ok": True}, True), ({}, False)])
def test_what_closes_a_card(last, closes):
    assert landing.closes(last) is closes


def test_the_services_of_a_default_verification_are_in_the_history(tmp_path):
    fs, fid = finished(tmp_path)
    at = fs.integrate(fid, {})["landed_at"]
    fs.installed("/p/alfa", at, "default", ["db", "web"])
    assert stored(fs, fid)["history"][-1]["note"] == "db, web"
