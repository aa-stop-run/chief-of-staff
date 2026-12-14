"""What is left to decide on a finished request: integrate its branch, install the project, or nothing (scripts/landing.py)."""
import pytest

import landing


def ev(event):
    return {"at": "2026-01-01T00:00:00+00:00", "stage": "review", "event": event, "note": ""}


def req(*events, committed=True, **kw):
    return {"id": "x-1", "kind": "fix", "status": "done", "path": "/p/alfa",
            "history": ([ev("committed")] if committed else []) + [ev(e) for e in events], **kw}


def fin(exists=True, merged=False):
    return {"branch": "feat/x-1", "exists": exists, "merged": merged, "into": "main", "worktree": True, "dirty": 0}


def test_a_committed_unmerged_branch_waits_to_be_integrated():
    old = req()
    del old["kind"]                      # requests from before the types existed are features
    assert landing.step(req(), fin(), True) == "integrate"
    assert landing.step(old, fin(), False) == "integrate"


@pytest.mark.parametrize("facts", [fin(merged=True), fin(exists=False), None])
def test_merged_by_hand_or_branch_gone_is_over(facts):
    assert landing.step(req(), facts, True) == ""


def test_a_rejected_push_keeps_the_integrate_step():
    assert landing.step(req("integration failed"), fin(merged=True), True) == "integrate"
    assert landing.step(req("integration failed", "integrated"), fin(merged=True), True) == ""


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
